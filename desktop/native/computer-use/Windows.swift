import AppKit
import ApplicationServices

struct DisplayGeometry: Equatable {
  let display: CGDirectDisplayID
  let bounds: CGRect
  let scale: CGFloat
  let rotation: Double
  let pixelsWide: Int
  let pixelsHigh: Int

  @MainActor static func active() -> [Self] {
    NSScreen.screens.compactMap { screen in
      guard let id = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID,
        let mode = CGDisplayCopyDisplayMode(id)
      else { return nil }
      return Self(
        display: id, bounds: CGDisplayBounds(id), scale: screen.backingScaleFactor,
        rotation: CGDisplayRotation(id), pixelsWide: mode.pixelWidth, pixelsHigh: mode.pixelHeight)
    }.sorted { $0.display < $1.display }
  }
}

// AX is the identity owner. WindowServer numbers are only witnesses used for
// capture and pointer dispatch. The public SDK has no AX-to-CG conversion.
struct WindowSurface {
  let id: CGWindowID
  let bounds: CGRect
  let title: String?
  let visible: Bool
  let layer: Int?

  static func read(pid: pid_t, id: CGWindowID? = nil) -> [Self]? {
    guard
      let rows = CGWindowListCopyWindowInfo(
        id == nil ? .excludeDesktopElements : .optionIncludingWindow, id ?? kCGNullWindowID
      ) as? [JSON]
    else { return nil }
    return rows.compactMap { row in
      guard row[kCGWindowOwnerPID as String] as? pid_t == pid,
        let number = row[kCGWindowNumber as String] as? CGWindowID,
        let raw = row[kCGWindowBounds as String] as? JSON,
        let rect = CGRect(dictionaryRepresentation: raw as CFDictionary),
        !rect.isEmpty, !rect.isInfinite
      else { return nil }
      return Self(
        id: number, bounds: rect, title: row[kCGWindowName as String] as? String,
        visible: row[kCGWindowIsOnscreen as String] as? Bool ?? false,
        layer: row[kCGWindowLayer as String] as? Int)
    }
  }

  static func unique(bounds: CGRect?, title: String?, among surfaces: [Self],
                     peers: [(bounds: CGRect?, title: String?)]) -> Self? {
    guard let bounds, peers.allSatisfy({ $0.bounds != nil }) else { return nil }
    let windows = peers.filter { $0.bounds == bounds }
    let sameFrame = surfaces.filter { $0.bounds == bounds }
    guard windows.count == sameFrame.count, let candidate = sameFrame.first else { return nil }
    if sameFrame.count > 1 {
      // The public APIs share no window identifier. Require a complete
      // one-to-one match inside this process and rectangle, never z-order.
      let names = Set(windows.compactMap(\.title).filter { !$0.isEmpty })
      guard let title, names.count == windows.count,
            Set(sameFrame.compactMap(\.title)) == names else { return nil }
      return sameFrame.first { $0.title == title }
    }
    if let title, !title.isEmpty, let other = candidate.title, !other.isEmpty, title != other { return nil }
    return candidate
  }
}

struct WindowFocus: Equatable {
  let window: AXUIElement?
  let control: AXUIElement?

  init(_ target: NativeTarget) throws {
    var focused = axAsElement(try axAttribute(target.appAX, kAXFocusedWindowAttribute))
    let element = axAsElement(try axAttribute(target.appAX, kAXFocusedUIElementAttribute))
    guard [focused, element].compactMap({ $0 }).allSatisfy({ axHasPID($0, target.pid) }) else {
      throw NativeError("wrong_focus", "A different process has focus. Check the selected application.")
    }
    if let element, let owner = try axEnclosingWindow(element, pid: target.pid) {
      // AXFocusedWindow may name the document while its sheet receives input.
      if let base = focused, !CFEqual(base, owner) {
        guard let parent = axAsElement(try axAttribute(owner, kAXParentAttribute)),
          CFEqual(parent, base)
        else {
          throw NativeError("wrong_focus", "Window and control focus disagree. Check the application.")
        }
      }
      focused = owner
    }
    window = focused
    control = element
  }
}

private struct WindowRef: Hashable {
  let observationId: String
  let index: Int
  var json: JSON { ["observationId": observationId, "index": index] }

  init(_ observationId: String, _ index: Int) {
    self.observationId = observationId
    self.index = index
  }

  init?(_ data: JSON?) {
    guard let data, let id = data["observationId"] as? String, !id.isEmpty,
      let index = data["index"] as? Int, index > 0
    else { return nil }
    self.init(id, index)
  }
}

private let revoked = NativeError(
  "stale_target", "The original window is no longer available. List and select a window again.")
private let unreadable = NativeError(
  "incomplete", "Cannot verify the original window. Check the application and list its windows again.")

// Hold the native object, never a serialized pointer. Destruction revokes even
// when an app immediately reopens a same-sized window at the same location.
private final class WindowLifetime {
  let instance: JSON
  let app: NSRunningApplication
  let element: AXUIElement
  var number: CGWindowID?
  private var observer: AXObserver?
  private(set) var destroyed = false
  var observingDestruction: Bool { observer != nil }

  init(_ target: NativeTarget, element: AXUIElement, number: CGWindowID?) {
    app = target.app
    instance = target.identity["instance"] as? JSON ?? [:]
    self.element = element
    self.number = number
    var listener: AXObserver?
    guard
      AXObserverCreate(
        target.pid,
        { _, _, _, context in
          guard let context else { return }
          Unmanaged<WindowLifetime>.fromOpaque(context).takeUnretainedValue().destroyed = true
        }, &listener) == .success, let listener,
      AXObserverAddNotification(
        listener, element, kAXUIElementDestroyedNotification as CFString,
        Unmanaged.passUnretained(self).toOpaque()) == .success
    else { return }
    observer = listener
    CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(listener), .commonModes)
  }

  deinit {
    if let observer {
      CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .commonModes)
    }
  }

  func belongs(to target: NativeTarget) -> Bool {
    !destroyed && !app.isTerminated && app == target.app
      && (instance as NSDictionary).isEqual(to: target.identity["instance"] as? JSON ?? [:])
  }
}

private struct WindowRow {
  let element: AXUIElement
  let parent: AXUIElement?
  let title: String?
  let bounds: CGRect?
  let minimized: Bool?
  let modal: Bool?
  var surface: WindowSurface?
}

struct WindowList {
  let rows: [JSON]
  let issues: [String]
  var json: JSON { ["windows": rows, "complete": issues.isEmpty, "issues": issues] }
}

@MainActor final class WindowStore {
  private var windows: [WindowRef: WindowLifetime] = [:]

  private func requireAX() throws {
    guard AXIsProcessTrusted() else {
      throw NativeError(
        "permission_required", "Enable Accessibility to verify the selected window.",
        meta: ["requiredGrant": "accessibility"])
    }
  }

  private func discover(_ target: NativeTarget) throws -> (rows: [WindowRow], issues: [String]) {
    try requireAX()
    guard let roots = try axAttribute(target.appAX, kAXWindowsAttribute) as? [AXUIElement] else {
      return ([], ["The application does not expose AXWindows. Select app scope to inspect its accessible content."])
    }
    var issues = Set<String>()
    var rows: [WindowRow] = []
    var seen = Set<AXUIElement>()
    var pending = roots.map { ($0, nil as AXUIElement?) }
    var offset = 0
    while offset < pending.count {
      try Task.checkCancellation()
      let (element, container) = pending[offset]
      offset += 1
      guard seen.insert(element).inserted else { continue }
      guard axHasPID(element, target.pid), let kind = try? AXKind(element), kind.isWindow else {
        issues.insert("A window belongs to another process or could not be verified.")
        continue
      }
      let title: String?
      do {
        title = try axAttribute(element, kAXTitleAttribute) as? String
      } catch {
        issues.insert("A window title could not be read. Select it by windowId.")
        title = nil
      }
      let parent = container ?? axAsElement(try? axAttribute(element, kAXParentAttribute))
      let bounds = try? axBounds(element)
      let minimized = try? axAttribute(element, kAXMinimizedAttribute) as? Bool
      let modal = kind.role == kAXSheetRole ? true : try? axAttribute(element, kAXModalAttribute) as? Bool
      rows.append(
        WindowRow(
          element: element, parent: parent, title: title,
          bounds: bounds, minimized: minimized, modal: modal))
      do {
        let children = try axAttribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []
        for child in children {
          guard axHasPID(child, target.pid) else {
            issues.insert("An embedded surface belongs to a different process.")
            continue
          }
          guard let kind = try? AXKind(child) else {
            issues.insert("An attached element could not be checked for window ownership.")
            continue
          }
          if kind.isWindow { pending.append((child, element)) }
        }
      } catch {
        issues.insert("Some attached windows or sheets could not be checked.")
      }
    }
    let surfaces = WindowSurface.read(pid: target.pid) ?? []
    let peers = rows.map { ($0.bounds, $0.title) }
    for index in rows.indices {
      rows[index].surface = WindowSurface.unique(
        bounds: rows[index].bounds, title: rows[index].title,
        among: surfaces, peers: peers)
    }
    if surfaces.contains(where: { surface in
      surface.visible && surface.layer == 0 && !rows.contains { $0.bounds == surface.bounds }
    }) {
      issues.insert("A visible window has no matching accessibility object. Its identity cannot be verified.")
    }
    return (rows, issues.sorted())
  }

  func list(_ target: NativeTarget, observationId: String) throws -> WindowList {
    try bind(discover(target), to: target, observationId: observationId)
  }

  private func bind(_ sample: (rows: [WindowRow], issues: [String]), to target: NativeTarget,
                    observationId: String) throws -> WindowList {
    try validateInstance(target)
    let live = Set(sample.rows.map(\.element))
    windows = windows.filter { _, item in
      !item.destroyed && !item.app.isTerminated
        && (!item.belongs(to: target) || !sample.issues.isEmpty || live.contains(item.element))
    }
    var references: [AXUIElement: WindowRef] = [:]
    for (offset, row) in sample.rows.enumerated() {
      if let existing = windows.first(where: {
        CFEqual($0.value.element, row.element) && $0.value.belongs(to: target)
      }) {
        if let number = existing.value.number, let current = row.surface?.id, current != number {
          windows.removeValue(forKey: existing.key)
        } else {
          if existing.value.number == nil { existing.value.number = row.surface?.id }
          references[row.element] = existing.key
          continue
        }
      }
      let ref = WindowRef(observationId, offset + 1)
      guard windows[ref] == nil else { throw revoked }
      windows[ref] = WindowLifetime(target, element: row.element, number: row.surface?.id)
      references[row.element] = ref
    }
    let front = NSWorkspace.shared.frontmostApplication
    let focus = try? WindowFocus(target)
    let rows: [JSON] = try sample.rows.map { row in
      guard let reference = references[row.element] else { throw unreadable }
      let foreground = front.flatMap { app -> Bool? in
        guard app == target.app else { return false }
        return focus?.window.map { CFEqual($0, row.element) }
      }
      let visible = target.app.isHidden || row.minimized == true ? false : row.surface?.visible
      return [
        "ref": reference.json,
        "parent": row.parent.flatMap { references[$0]?.json } as Any? ?? NSNull(),
        "title": row.title ?? row.surface?.title ?? "",
        "bounds": row.bounds.map(rectJSON) as Any? ?? NSNull(), "unit": "point",
        "visible": visible as Any? ?? NSNull(),
        "minimized": row.minimized as Any? ?? NSNull(),
        "onCurrentDesktop": visible == true ? true as Any : NSNull(),
        "foreground": foreground as Any? ?? NSNull(), "modal": row.modal as Any? ?? NSNull(),
      ]
    }
    return WindowList(rows: rows, issues: sample.issues)
  }

  func windowIdentity(_ window: AXUIElement, in target: NativeTarget) -> JSON? {
    windows.first { CFEqual($0.value.element, window) && $0.value.belongs(to: target) }?.key.json
  }

  func isForeground(_ target: NativeTarget) -> Bool? {
    guard let front = NSWorkspace.shared.frontmostApplication else { return nil }
    guard front == target.app else { return false }
    guard let window = target.window else { return true }
    guard let focus = try? WindowFocus(target), let focused = focus.window else { return nil }
    return CFEqual(focused, window)
  }

  private func validateInstance(_ target: NativeTarget) throws {
    guard let identity = target.identity["instance"] as? JSON,
      try MacInstance.resolve(identity) == target.app
    else { throw revoked }
  }

  func resolve(_ identity: JSON, observing: String? = nil) throws -> (target: NativeTarget, rows: [JSON]) {
    guard let instance = identity["instance"] as? JSON else { throw revoked }
    let app = try MacInstance.resolve(instance)
    let ax = AXUIElementCreateApplication(app.processIdentifier)
    let displays = DisplayGeometry.active()
    let target = NativeTarget(
      app: app, appAX: ax, window: nil, windowID: nil,
      bounds: nil, identity: identity, displays: displays)
    guard identity["window"] != nil else { return (target, []) }
    guard let ref = WindowRef(identity["window"] as? JSON), let original = windows[ref],
      original.belongs(to: target)
    else { throw revoked }
    let sample = try discover(target)
    guard let row = sample.rows.first(where: { CFEqual($0.element, original.element) }) else {
      if !sample.issues.isEmpty { throw unreadable }
      windows.removeValue(forKey: ref)
      throw revoked
    }
    if let number = original.number, let current = row.surface?.id, number != current {
      windows.removeValue(forKey: ref)
      throw revoked
    }
    if original.number == nil { original.number = row.surface?.id }
    try validateInstance(target)
    // Reuse the ownership check for window-only observations, including image-only reads.
    // Never infer a dialog from the previous list or include its contents in the target tree.
    let rows = try observing.map { try bind(sample, to: target, observationId: $0).rows } ?? []
    let selected = NativeTarget(
      app: app, appAX: ax, window: original.element, windowID: row.surface?.id,
      bounds: row.bounds, identity: identity, displays: displays)
    return (selected, rows)
  }

  // Held input watches destruction even while the caller is idle. Every
  // actual dispatch still calls checkOwner or check.
  func checkLifetime(_ target: NativeTarget) throws {
    guard !target.app.isTerminated else { throw revoked }
    guard let window = target.window else { return }
    guard let ref = WindowRef(target.identity["window"] as? JSON), let lifetime = windows[ref],
      !lifetime.destroyed, lifetime.app == target.app, CFEqual(lifetime.element, window)
    else { throw revoked }
    if !lifetime.observingDestruction { try checkOwner(target) }
  }

  // A minimized window can lose its WindowServer surface. Restoring it via
  // AX requires the original living AX object and its own application root.
  func checkAccessibilityOwner(_ target: NativeTarget) throws {
    try validateInstance(target)
    guard let window = target.window else { return }
    try requireAX()
    guard let ref = WindowRef(target.identity["window"] as? JSON), let lifetime = windows[ref],
      lifetime.belongs(to: target), CFEqual(lifetime.element, window), axHasPID(window, target.pid)
    else { throw revoked }
    guard let roots = try axAttribute(target.appAX, kAXWindowsAttribute) as? [AXUIElement] else { throw unreadable }
    if !roots.contains(window) {
      var node = window
      var seen = Set<AXUIElement>()
      while !roots.contains(node) {
        guard seen.insert(node).inserted,
          let parent = axAsElement(try axAttribute(node, kAXParentAttribute)), axHasPID(parent, target.pid),
          try AXKind(parent).isWindow,
          let siblings = try axAttribute(parent, kAXChildrenAttribute) as? [AXUIElement],
          siblings.contains(node)
        else { throw revoked }
        node = parent
      }
    }
  }

  // Cleanup must remain reachable after a move or resize. It may never send
  // the release to a different application, window, or recycled window number.
  func checkOwner(_ target: NativeTarget) throws {
    try checkAccessibilityOwner(target)
    if let number = target.windowID {
      guard let ref = WindowRef(target.identity["window"] as? JSON), let lifetime = windows[ref] else {
        throw revoked
      }
      guard let surfaces = WindowSurface.read(pid: target.pid, id: number) else { throw unreadable }
      guard surfaces.count == 1, surfaces[0].id == number, number == lifetime.number else { throw revoked }
    }
  }

  func check(_ target: NativeTarget) throws {
    try checkOwner(target)
    guard let window = target.window else { return }
    // A temporarily unresponsive AX server cannot establish a move or resize.
    // Keep windows without any initial frame usable for semantic operations.
    let bounds: CGRect?
    if target.bounds != nil {
      bounds = try axBounds(window)
    } else {
      bounds = try? axBounds(window)
    }
    guard bounds == target.bounds, DisplayGeometry.active() == target.displays else {
      throw NativeError(
        "stale_observation", "Window or display geometry changed. Observe again.",
        meta: ["interference": ["geometry"]])
    }
    if let number = target.windowID {
      let candidates = WindowSurface.read(pid: target.pid)?.filter { $0.bounds == target.bounds }
      guard let candidates else { throw unreadable }
      if candidates.count > 1 {
        let sample = try discover(target)
        guard sample.rows.contains(where: {
          CFEqual($0.element, window) && $0.bounds == target.bounds && $0.surface?.id == number
        }) else { throw NativeError.stale }
        return
      }
      guard candidates.first?.id == number else {
        throw NativeError("stale_observation", "Window ownership or geometry became ambiguous. Observe again.")
      }
    }
  }
}
