import AppKit
import ApplicationServices
import CoreServices

@MainActor struct WindowEffect {
  var dispatch = "none"
  var via = "application"
  var deliveredTo: String?
  var paths = [String]()
  let previous: AXUIElement?

  init(_ target: NativeTarget?) {
    if let target, NSWorkspace.shared.frontmostApplication == target.app {
      previous = try? WindowFocus(target).window
    } else {
      previous = nil
    }
  }

  func json(_ target: NativeTarget?) -> JSON {
    var result: JSON = ["dispatch": dispatch, "via": via, "foregroundChanged": NSNull(), "pointerMoved": NSNull()]
    if !paths.isEmpty { result["path"] = paths.joined(separator: " → ") }
    if let deliveredTo { result["deliveredTo"] = deliveredTo }
    if let previous, let target, NSWorkspace.shared.frontmostApplication == target.app,
      let current = try? WindowFocus(target).window
    {
      result["foregroundChanged"] = !CFEqual(previous, current)
    }
    return result
  }

  mutating func submit(_ path: String, scope: String, using action: () -> Bool) throws {
    let hadPrefix = dispatch == "sent" || dispatch == "partial"
    paths.append(path)
    guard action() else {
      dispatch = hadPrefix ? "partial" : "none"
      throw NativeError("native_error", "macOS did not accept \(path). Check the window before continuing.")
    }
    via = "application"
    deliveredTo = scope
    dispatch = "sent"
  }

  mutating func accessibility(_ action: String, scope: String = "window", perform: () -> AXError) throws {
    paths.append(action)
    via = "accessibility"
    let status = perform()
    guard status == .success else {
      dispatch = dispatch == "none" ? "unknown" : "partial"
      throw NativeError(
        "native_error",
        "\(action) returned AXError \(status.rawValue). Check the application before repeating the request.")
    }
    deliveredTo = scope
    dispatch = "sent"
  }
}

extension WindowStore {
  func request(
    _ method: String, _ data: JSON, target: NativeTarget?, observationId: String?,
    check: () throws -> Void
  ) async throws -> JSON {
    try check()
    if method == "apps" { return try await applications(data, check: check) }
    if method == "windows", let target, let observationId {
      let result = try list(target, observationId: observationId)
      try check()
      return result.json
    }
    var effect = WindowEffect(target)
    do {
      var fields: JSON = [:]
      switch method {
      case "launch":
        guard let app = data["app"] as? JSON else { throw NativeError.invalid }
        fields = try await launch(app, effect: &effect, check: check)
      case "activate":
        guard let target else { throw NativeError.invalid }
        try await activate(target, effect: &effect, check: check)
      case "show":
        guard let target, let observationId else { throw NativeError.invalid }
        fields = try await show(target, observationId: observationId, effect: &effect, check: check)
      default:
        throw NativeError.invalid
      }
      try check()
      fields["effect"] = effect.json(target)
      return fields
    } catch {
      // Launch Services frequently wraps a useful OSStatus in a generic
      // Cocoa error. Keep its domain and code without exposing userInfo.
      let wrapper = error as NSError
      let cause = wrapper.userInfo[NSUnderlyingErrorKey] as? NSError ?? wrapper
      let failure =
        error as? NativeError
        ?? (error is CancellationError
          ? .cancelled
          : NativeError(
            "native_error",
            "\(method) failed (\(cause.domain) \(cause.code)): \(error.localizedDescription) Check the application before trying again."))
      throw failure.withEffect(effect.json(nil))
    }
  }

  private func launch(_ identity: JSON, effect: inout WindowEffect, check: () throws -> Void) async throws -> JSON {
    let existing = NSWorkspace.shared.runningApplications
    let config = NSWorkspace.OpenConfiguration()
    config.createsNewApplicationInstance = true
    config.allowsRunningApplicationSubstitution = false
    config.activates = false
    config.promptsUserIfNeeded = false
    config.addsToRecentItems = false
    let installation = try MacApplication.forLaunch(identity)
    try check()
    effect.paths.append("NSWorkspace.openApplication")
    effect.dispatch = "unknown"
    let result = try await NSWorkspace.shared.openApplication(
      at: URL(fileURLWithPath: installation.path, isDirectory: true), configuration: config)
    effect.dispatch = "sent"
    try check()
    guard let instance = MacInstance(result), instance.app == installation else {
      return [
        "outcome": "unknown", "instances": [JSON](),
        "warnings": [
          "Launch Services returned no verified instance of this installation. Check apps() and waitFor() before retrying."
        ],
      ]
    }
    effect.deliveredTo = "app"
    let outcome = existing.contains(result) ? "reused" : result.isFinishedLaunching ? "started" : "pending"
    return ["outcome": outcome, "instances": [instance.json]]
  }

  private func activate(_ target: NativeTarget, effect: inout WindowEffect, check: () throws -> Void) async throws {
    if let window = target.window {
      if isForeground(target) == true { return }
      guard !target.app.isHidden, (try axAttribute(window, kAXMinimizedAttribute) as? Bool) != true else {
        throw NativeError(
          "not_actionable", "The window is hidden or minimized. Use show() and check the window first.")
      }
      try raise(target, effect: &effect, check: check)
      await Task.yield()
      effect.dispatch = "partial"
      try check()
      try checkOwner(target)
      if isForeground(target) == true {
        effect.dispatch = "sent"
        return
      }
      // Only activate a background app after the requested window itself
      // became the keyboard receiver. Never activate whichever window wins.
      guard let current = try? WindowFocus(target).window, CFEqual(current, window) else {
        throw NativeError(
          "wrong_focus",
          "AXRaise was sent but macOS did not confirm the requested key window. Check windows() before continuing.")
      }
    }
    try check()
    try checkOwner(target)
    try effect.submit("NSRunningApplication.activate", scope: "app") {
      target.app.activate(options: [])
    }
    // NSRunningApplication publishes changing properties on a subsequent
    // turn of the main run loop. The dispatch does not prove activation.
    await Task.yield()
  }

  private func raise(_ target: NativeTarget, effect: inout WindowEffect, check: () throws -> Void) throws {
    var names: CFArray?
    guard let window = target.window,
      AXUIElementCopyActionNames(window, &names) == .success,
      (names as? [String])?.contains(kAXRaiseAction) == true
    else {
      throw NativeError(
        "unsupported", "macOS cannot raise this exact window. Verify the target or explicitly select app scope.")
    }
    try check()
    try checkOwner(target)
    try effect.accessibility(kAXRaiseAction) {
      AXUIElementPerformAction(window, kAXRaiseAction as CFString)
    }
  }

  private func reopen(_ target: NativeTarget, effect: inout WindowEffect, check: () throws -> Void) async throws {
    // The standard reopen event is addressed to the selected running PID.
    // Opening a bundle URL here could instead launch or wake another copy.
    let pid = target.pid
    let eventClass = AEEventClass(kCoreEventClass)
    let eventID = AEEventID(kAEReopenApplication)
    let permission = await Task.detached {
      let receiver = NSAppleEventDescriptor(processIdentifier: pid)
      return AEDeterminePermissionToAutomateTarget(receiver.aeDesc, eventClass, eventID, false)
    }.value
    guard permission == noErr else {
      throw NativeError(
        "permission_required",
        "The system did not permit the application's reopen event (\(permission)). Ask the user to show a window.")
    }
    let event = NSAppleEventDescriptor(
      eventClass: eventClass, eventID: eventID,
      targetDescriptor: NSAppleEventDescriptor(processIdentifier: pid),
      returnID: AEReturnID(kAutoGenerateReturnID), transactionID: AETransactionID(kAnyTransactionID))
    try check()
    try checkOwner(target)
    effect.paths.append("kAEReopenApplication")
    effect.dispatch = effect.dispatch == "none" ? "unknown" : "partial"
    _ = try event.sendEvent(options: [.noReply, .neverInteract], timeout: 0)
    effect.dispatch = "sent"
    effect.deliveredTo = "app"
  }

  private func show(
    _ target: NativeTarget, observationId: String, effect: inout WindowEffect,
    check: () throws -> Void
  ) async throws -> JSON {
    try checkAccessibilityOwner(target)
    let hidden = target.app.isHidden
    if hidden {
      try check()
      try effect.submit("NSRunningApplication.unhide", scope: "app") { target.app.unhide() }
      await Task.yield()
      try check()
      try checkAccessibilityOwner(target)
    }
    if let window = target.window {
      let minimized = try axAttribute(window, kAXMinimizedAttribute) as? Bool
      if minimized == true {
        if hidden { effect.dispatch = "partial" }
        guard axSettable(window, kAXMinimizedAttribute) == true else {
          throw NativeError(
            "not_actionable",
            "This window cannot be restored through Accessibility. Check windows() or ask the user to restore it.")
        }
        try check()
        try checkAccessibilityOwner(target)
        try effect.accessibility("AXMinimized=false") {
          AXUIElementSetAttributeValue(window, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
        }
      } else if !hidden, let number = target.windowID,
        WindowSurface.read(pid: target.pid, id: number)?.first?.visible == false
      {
        try raise(target, effect: &effect, check: check)
      }
    } else {
      guard let current = WindowSurface.read(pid: target.pid) else {
        throw NativeError(
          "incomplete", "Cannot verify whether the application already has a visible window. Check windows().")
      }
      let closed = (try axAttribute(target.appAX, kAXWindowsAttribute) as? [AXUIElement])?.isEmpty == true
      if (!hidden || closed) && !current.contains(where: { $0.visible && $0.layer == 0 }) {
        if hidden { effect.dispatch = "partial" }
        try await reopen(target, effect: &effect, check: check)
      }
    }
    if effect.dispatch == "sent" {
      // Allow the platform's configured unhide/deminiaturize animation
      // before reporting the actual visible result. Never repeat the action.
      try await Task.sleep(for: .seconds(NSAnimationContext.current.duration))
    }
    try check()
    return try effect.showResult(window: target.identity["window"] as? JSON) {
      try checkAccessibilityOwner(target)
      return try list(target, observationId: observationId)
    }
  }
}

extension WindowEffect {
  func showResult(window: JSON?, read: () throws -> WindowList) throws -> JSON {
    let current: WindowList
    do {
      current = try read()
    } catch let error as NativeError
      where dispatch == "sent" && ["incomplete", "unavailable", "native_error"].contains(error.code)
    {
      return ["restored": NSNull(), "warnings": [error.message]]
    }
    let relevant = current.rows.filter { row in
      guard let ref = window else { return true }
      return (ref as NSDictionary).isEqual(to: row["ref"] as? JSON ?? [:])
    }
    if window != nil && relevant.isEmpty && current.issues.isEmpty {
      throw NativeError("stale_target", "The original window was closed. List its application windows again.")
    }
    let visible = relevant.filter { $0["visible"] as? Bool == true }
    var result: JSON = ["restored": NSNull()]
    if !visible.isEmpty {
      result["restored"] = dispatch == "sent"
    } else if current.issues.isEmpty && relevant.allSatisfy({ $0["visible"] as? Bool == false }) {
      result["restored"] = false
    }
    if visible.count == 1, dispatch == "sent" { result["window"] = visible[0] }
    if !current.issues.isEmpty { result["warnings"] = current.issues }
    return result
  }
}
