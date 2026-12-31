import AppKit
import ApplicationServices

// AX owns object identity, parentage and hit testing. Only references from the
// selected application may be inspected, even for a sheet embedded by AppKit.
func axHasPID(_ element: AXUIElement, _ pid: pid_t) -> Bool {
  var actual: pid_t = 0
  return AXUIElementGetPid(element, &actual) == .success && actual == pid
}

func axWritability(_ element: AXUIElement, _ name: String) -> (status: AXError, writable: Bool) {
  var writable: DarwinBoolean = false
  let status = AXUIElementIsAttributeSettable(element, name as CFString, &writable)
  return (status, writable.boolValue)
}

func axSettable(_ element: AXUIElement, _ name: String) -> Bool? {
  let result = axWritability(element, name)
  return result.status == .success ? result.writable : nil
}

func axAsElement(_ raw: CFTypeRef?) -> AXUIElement? {
  guard let raw, CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
  return (raw as! AXUIElement)
}

struct AXKind {
  let role: String
  let subrole: String?

  init(role: String, subrole: String? = nil) {
    self.role = role
    self.subrole = subrole
  }

  init(_ element: AXUIElement) throws {
    guard let role = try axAttribute(element, kAXRoleAttribute) as? String, !role.isEmpty else {
      throw NativeError("incomplete", "AXRole unavailable. Read the control again.")
    }
    let subrole = try axAttribute(element, kAXSubroleAttribute)
    guard subrole == nil || subrole is String else {
      throw NativeError("incomplete", "Invalid AXSubrole. Read the control again.")
    }
    self.init(role: role, subrole: subrole as? String)
  }

  var isWindow: Bool {
    [kAXWindowRole, kAXSheetRole, kAXDrawerRole, kAXPopoverRole].contains(role)
  }
  var isStandardWindow: Bool { role == kAXWindowRole && subrole == kAXStandardWindowSubrole }
  var secure: Bool { role == kAXSecureTextFieldSubrole || subrole == kAXSecureTextFieldSubrole }
}

// AXWindow can refer to a sheet's parent window. Walk to the first window
// boundary and check every process before reading any of its attributes.
private struct AXAncestry {
  var window: AXUIElement?
  var menuBar: AXUIElement?
  var secure = false

  init(_ element: AXUIElement, pid: pid_t) throws {
    var next: AXUIElement? = element
    var seen = Set<AXUIElement>()
    while let node = next {
      guard axHasPID(node, pid), seen.insert(node).inserted else { break }
      let kind = try AXKind(node)
      secure = secure || kind.secure
      if kind.isWindow {
        window = node
        return
      }
      if kind.role == kAXMenuBarRole {
        menuBar = node
        return
      }
      if kind.role == kAXApplicationRole { return }
      next = axAsElement(try axAttribute(node, kAXParentAttribute))
    }
    throw NativeError(
      "stale_observation", "AX parentage cannot be verified. Observe the target again.")
  }
}

func axEnclosingWindow(_ element: AXUIElement, pid: pid_t) throws -> AXUIElement? {
  try AXAncestry(element, pid: pid).window
}

func axProtected(_ element: AXUIElement) throws -> Bool {
  var pid: pid_t = 0
  guard AXUIElementGetPid(element, &pid) == .success else {
    throw NativeError("stale_observation", "AX control unavailable. Observe the target again.")
  }
  return try AXAncestry(element, pid: pid).secure
}

let secureField = NativeError(
  "secure_input", "Protected input requires user control. Use computer.handoff().")

enum AXHitPurpose {
  case control, directPoint, system

  // A popup may publish the same list as its children and as descendants of
  // the opener. Only a directed point can use that surface without claiming
  // the opener's control. The two independent AX walks must agree by identity.
  func acceptsPopup(
    hit: AXUIElement, localHit: AXUIElement, secure: Bool,
    windowID: CGWindowID?, bounds: CGRect, surfaces: () -> [WindowSurface]?
  ) throws -> Bool {
    guard self == .directPoint, CFEqual(hit, localHit) else { return false }
    guard !secure else { throw secureField }
    guard let windowID, let current = surfaces(), current.count == 1,
      current[0].id == windowID, current[0].bounds == bounds, current[0].visible
    else { throw NativeError.stale }
    return true
  }
}

extension Driver {
  func resolveElement(_ value: Any, in target: NativeTarget) throws -> AXUIElement {
    guard let ref = value as? JSON else {
      throw NativeError("invalid_argument", "An observation and element index are required.")
    }
    do {
      let element = try reference(ref, in: target)
      try checkElement(element, in: target)
      return element
    } catch let error as NativeError where error.code == "stale_target" {
      // An invalid AX child alone does not retire its containing window.
      try windows.check(target)
      throw NativeError.stale
    }
  }

  func checkElement(_ element: AXUIElement, in target: NativeTarget) throws {
    try check()
    try windows.check(target)
    let path = try AXAncestry(element, pid: target.pid)
    guard !path.secure else { throw secureField }
    guard let window = target.window else { return }
    if let owner = path.window, CFEqual(owner, window) { return }
    if let bar = path.menuBar, let current = try scopedMenuBar(target), CFEqual(current, bar) {
      return
    }
    throw NativeError("stale_observation", "AX control left its window. Observe the target again.")
  }

  // App menus operate on the currently focused document. They are only
  // applicable to a selected window while both main and focused match it.
  func scopedMenuBar(_ target: NativeTarget) throws -> AXUIElement? {
    if let window = target.window {
      guard let main = try axAttribute(target.appAX, kAXMainWindowAttribute),
        let focused = try WindowFocus(target).window,
        CFEqual(main, window), CFEqual(focused, window),
        try AXKind(window).standardRole() == "window"
      else { return nil }
    }
    return axAsElement(try axAttribute(target.appAX, kAXMenuBarAttribute))
  }

  // Only the actual AX receiver is evidence of a conflict. A newly opened sheet
  // may not have an identity yet. A failed lookup must preserve the input error.
  private func conflict(_ code: String, _ message: String, _ receiver: AXUIElement?,
                        in target: NativeTarget) -> NativeError {
    guard let receiver, let observationID, axHasPID(receiver, target.pid),
      let list = try? windows.list(target, observationId: observationID),
      let ref = windows.windowIdentity(receiver, in: target),
      let row = list.rows.first(where: { ($0["ref"] as? NSDictionary)?.isEqual(to: ref) == true })
    else { return NativeError(code, message + " Check computer.windows().") }
    return NativeError(code, message, meta: ["receiverWindow": row])
  }

  func keyboardFocus(_ target: NativeTarget, requiresControl: Bool) throws
    -> (window: AXUIElement, control: AXUIElement?)
  {
    try check()
    try windows.check(target)
    let focus = try WindowFocus(target)
    guard let window = focus.window, try AXKind(window).isWindow else {
      throw NativeError("wrong_focus", "Cannot verify the keyboard receiver window. Check the application's windows.")
    }
    if let expected = target.window, !CFEqual(window, expected) {
      throw conflict("wrong_focus", "Another window in this app has keyboard focus.", window, in: target)
    }
    let noReceiver = NativeError("wrong_focus",
      "The window has focus but no receiving control can be verified. Observe the intended field or menu. If you cannot locate it, ask the user to focus it.")
    if let control = focus.control {
      let path = try AXAncestry(control, pid: target.pid)
      guard !path.secure else { throw secureField }
      if requiresControl && (path.window == nil || CFEqual(window, control)) { throw noReceiver }
    } else if requiresControl {
      throw noReceiver
    }
    return (window, focus.control)
  }

  func hitTest(_ point: CGPoint, in target: NativeTarget, purpose: AXHitPurpose) throws -> AXUIElement? {
    try check()
    let x = Float(point.x)
    let y = Float(point.y)
    guard let rect = target.bounds, let expected = target.window, rect.contains(point),
      x.isFinite, y.isFinite, rect.contains(CGPoint(x: CGFloat(x), y: CGFloat(y)))
    else { throw NativeError("out_of_bounds", "Use a point within the selected window.") }
    let app = purpose == .system ? AXUIElementCreateSystemWide() : target.appAX
    var found: AXUIElement?
    let status = AXUIElementCopyElementAtPosition(app, x, y, &found)
    if status == .noValue { return nil }
    guard status == .success, let found else {
      throw NativeError(
        "incomplete", "AX hit test unavailable (\(status.rawValue)). Check the window.")
    }
    guard axHasPID(found, target.pid) else {
      throw NativeError(
        "obstructed", "A different application covers that point. Check the window.")
    }
    var hit = found
    var path = try AXAncestry(hit, pid: target.pid)
    if purpose != .system, let other = path.window, !CFEqual(other, expected) {
      let ordinary = try AXKind(other).isStandardWindow
        && axAttribute(other, kAXModalAttribute) as? Bool != true
        && axAsElement(axAttribute(other, kAXParentAttribute)) == target.appAX
      if ordinary || purpose == .directPoint {
        let local: AXUIElement
        do {
          local = try hitInCoveredWindow(expected, at: point, pid: target.pid)
        } catch let error as NativeError where !ordinary && ["obstructed", "incomplete"].contains(error.code) {
          throw conflict("obstructed", "Another window received the app's hit test.", other, in: target)
        }
        if try purpose.acceptsPopup(
          hit: found, localHit: local, secure: path.secure,
          windowID: target.windowID, bounds: rect,
          surfaces: { WindowSurface.read(pid: target.pid, id: target.windowID) })
        {
          return nil
        }
        if ordinary {
          hit = local
          path = try AXAncestry(hit, pid: target.pid)
        }
      }
    }
    guard let window = path.window, CFEqual(window, expected) else {
      throw conflict("obstructed", "The hit could not be attributed to the selected window.", path.window, in: target)
    }
    guard !path.secure else { throw secureField }
    return hit
  }
}
