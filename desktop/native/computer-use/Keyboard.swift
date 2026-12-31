import AppKit
import Carbon.HIToolbox

private let heldConflict = NativeError(
  "input_conflict", "That key or a conflicting modifier is held. Check status() and release the original input first.")
private let hardwareConflict = NativeError(
  "interference", "A physical key conflicts with system input. Check held keys before continuing.")
private let focusChanged = NativeError(
  "wrong_focus", "Keyboard focus changed. Inspect the intended control before continuing.",
  meta: ["interference": ["focus"]])

// One gesture owns exactly the prefix it posted. The stack is drained even
// if cancellation or a changed receiver prevents subsequent key downs.
struct KeySequence {
  let strokes: [KeyStroke]
  private(set) var pressed = 0

  init(_ keys: [MacKey], source: CGEventSource, flags: CGEventFlags) throws {
    var current = flags
    strokes = try keys.map { key in
      let stroke = try KeyStroke(key, source: source, flags: current)
      current.formUnion(key.flag)
      return stroke
    }
  }

  mutating func start(_ send: (KeyStroke) throws -> Void) throws {
    for stroke in strokes {
      try send(stroke)
      pressed += 1
    }
  }

  mutating func finish(_ release: (KeyStroke) throws -> Void) throws {
    var issue: Error?
    while pressed > 0 {
      pressed -= 1
      do { try release(strokes[pressed]) } catch { issue = error }
    }
    if let issue { throw issue }
  }
}

private func keyboardSource() throws -> CGEventSource {
  guard let source = CGEventSource(stateID: .privateState) else {
    throw NativeError("native_error", "Cannot create a private Quartz event source.")
  }
  source.localEventsSuppressionInterval = 0
  return source
}

private func physicalKeyHeld(_ key: MacKey) -> Bool {
  guard let code = key.physicalCode else { return false }
  return CGEventSource.keyState(.hidSystemState, key: code)
}

func noPhysicalKeys(_ keys: [MacKey]) throws {
  let modifiers: CGEventFlags = [.maskCommand, .maskAlternate, .maskControl, .maskShift, .maskSecondaryFn]
  guard CGEventSource.flagsState(.hidSystemState).intersection(modifiers).isEmpty,
    !keys.contains(where: physicalKeyHeld)
  else { throw hardwareConflict }
}

@MainActor private func postKey(_ event: CGEvent, to target: NativeTarget, route: String) {
  event.timestamp = DispatchTime.now().uptimeNanoseconds
  if route == "system" { event.post(tap: .cgSessionEventTap) }
  else { event.postToPid(target.pid) }
}

extension Driver {
  var keyNames: [String] { MacKey.keys.map(\.name) }
  var modifierNames: [String] { ["primary"] + MacKey.modifiers.map(\.name) }
  func canonicalKey(_ name: String) throws -> String { try MacKey.parse(name).name }

  private func keyRoute(_ target: NativeTarget, _ route: String) throws {
    try check()
    guard CGPreflightPostEventAccess() else {
      throw NativeError("permission_required", "Allow macOS input access for Pulsara in System Settings.",
                        meta: ["requiredGrant": "accessibility"])
    }
    guard !IsSecureEventInputEnabled() else {
      throw NativeError("secure_input", "macOS Secure Input is active. Use computer.handoff() for protected input.")
    }
    if route == "system" {
      guard target.window != nil else {
        throw NativeError("unsupported", "Select a window for system input.")
      }
      guard windows.isForeground(target) == true else {
        throw NativeError("wrong_focus",
          "System keyboard input requires the selected window in front. Check the foreground window.",
          meta: ["interference": ["focus"]])
      }
    } else if route != "direct" { throw NativeError.invalid }
  }

  private func checkKeys(_ keys: [MacKey], route: String) throws {
    let names = Set(keys.map(\.name))
    guard !held.contains(where: { $0.key.map(names.contains) == true }) else { throw heldConflict }
    if route == "system" { try noPhysicalKeys(keys) }
  }

  func checkKeyReceiver(_ current: (window: AXUIElement, control: AXUIElement?),
                        initial: (window: AXUIElement, control: AXUIElement?)) throws {
    guard CFEqual(current.window, initial.window), current.control == initial.control,
      held.allSatisfy({ $0.receiver == nil || $0.receiver == current.window })
    else { throw focusChanged }
  }

  func prepareDown(_ key: MacKey, repeating: Bool, source: CGEventSource,
                   target: NativeTarget, route: String) throws -> KeyStroke {
    try allowInput(target, route: route)
    let alreadyDown = held.contains { $0.key == key.name }
    guard repeating == alreadyDown, !repeating || key.flag.isEmpty else { throw heldConflict }
    let stroke = try KeyStroke(key, source: source, flags: heldFlags)
    // AppKit discards synthetic hardware autorepeat packets posted to a PID
    // (both active and background windows). A directed repeat is one more
    // down on the existing hold, with no second release. See the fixture's
    // cursor readback across a surrogate pair.
    if repeating && route == "system" {
      stroke.down.setIntegerValueField(.keyboardEventAutorepeat, value: 1)
    }
    return stroke
  }

  // Explicit keys can be released in any order. Their key-up flags must
  // reflect the other keys still held, not those present at the original down.
  private func retainKey(_ stroke: KeyStroke, target: NativeTarget, route: String,
                         uncertain: Bool, receiver: AXUIElement? = nil) {
    recordDown(target: target, route: route, key: stroke.key.name, flags: stroke.key.flag,
               uncertain: uncertain, receiver: receiver) { [weak self] in
      guard let self else { throw NativeError.cancelled }
      stroke.up.flags = self.heldFlags.subtracting(stroke.key.flag)
      try self.postRelease(stroke, target: target, route: route)
    }
  }

  private func postRelease(_ stroke: KeyStroke, target: NativeTarget, route: String) throws {
    if route == "direct" {
      // Releasing an app-directed key requires the original process, even
      // after authorization loss. Never switch a stale direct release to HID.
      guard let instance = target.identity["instance"] as? JSON,
        try MacInstance.resolve(instance) == target.app else { throw NativeError.stale }
    }
    if route == "system" && physicalKeyHeld(stroke.key) { throw hardwareConflict }
    guard CGPreflightPostEventAccess() else {
      throw NativeError("permission_required", "macOS input access was revoked. Check any held keys.",
                        meta: ["requiredGrant": "accessibility"])
    }
    if route == "system" {
      stroke.up.flags.formUnion(CGEventSource.flagsState(.hidSystemState))
    }
    postKey(stroke.up, to: target, route: route)
  }

  private func releaseTemporary(_ stroke: KeyStroke, target: NativeTarget, route: String) throws {
    do { try postRelease(stroke, target: target, route: route) }
    catch {
      retainKey(stroke, target: target, route: route, uncertain: true)
      throw error
    }
  }

  func pressModifiers(_ names: [String], target: NativeTarget, route: String) throws
    -> (flags: CGEventFlags, release: () throws -> Void)
  {
    let keys = try MacKey.parseModifiers(names)
    try checkKeys(keys, route: route)
    let flags = keys.reduce(heldFlags) { $0.union($1.flag) }
    // A direct mouse event carries its modifiers in the window envelope.
    // Sending independent keyboard events could reach another document.
    guard !keys.isEmpty, route == "system" else { return (flags, {}) }
    var sequence = try KeySequence(keys, source: keyboardSource(), flags: heldFlags)
    let release = {
      try sequence.finish { try self.releaseTemporary($0, target: target, route: route) }
    }
    do {
      try sequence.start { stroke in
        _ = try keyboardFocus(target, requiresControl: false)
        try keyRoute(target, route)
        try noPhysicalKeys([stroke.key])
        postKey(stroke.down, to: target, route: route)
      }
    } catch {
      let started = sequence.pressed != 0
      var failure = (error as? NativeError) ?? .cancelled
      do { try release() } catch { failure = (error as? NativeError) ?? failure }
      throw failure.withEffect(["dispatch": started ? "partial" : "none", "via": route])
    }
    return (flags, release)
  }

  func keyboard(_ method: String, _ args: [Any], target: NativeTarget) async throws -> JSON {
    guard (1...2).contains(args.count), let options = args.count == 2 ? args[1] as? JSON : [:]
    else { throw NativeError.invalid }
    for (field, value) in options {
      switch field {
      case "route" where value is String, "expectFocus" where value is JSON: break
      case "format" where method == "paste" && value is String: break
      case "holdMs" where method == "pressKey": break
      case "repeat" where method == "down" && CFGetTypeID(value as CFTypeRef) == CFBooleanGetTypeID(): break
      default: throw NativeError.invalid
      }
    }
    let route = options["route"] as? String ?? "direct"
    let text = args[0] as? String
    let paste = method == "paste"
    let typing = method == "typeText"
    let needsControl = paste || typing || options["expectFocus"] != nil
    let path = route == "direct" ? "CGEvent.postToPid" : "CGEvent.post(cgSessionEventTap)"
    var effect: JSON = ["dispatch": "none", "via": paste ? "clipboard" : route,
                        "path": paste ? "NSPasteboard + Command-V via \(path)" : path]
    var clipboard: MacClipboard?
    if paste {
      effect["clipboard"] = "unchanged"
      effect["consumed"] = NSNull()
    }
    do {
      try keyRoute(target, route)
      let expected = try options["expectFocus"].map { try resolveElement($0, in: target) }
      let initial = try keyboardFocus(target, requiresControl: needsControl)
      if let expected, initial.control != expected {
        throw NativeError("wrong_focus",
          "The focused control differs from expectFocus. Observe the intended control before continuing.",
          meta: ["interference": ["focus"]])
      }
      let source = try keyboardSource()
      func recheck() throws {
        let focus = try keyboardFocus(target, requiresControl: needsControl)
        try checkKeyReceiver(focus, initial: initial)
        try verifySelectedText(focus.control, target: target)
        try keyRoute(target, route)
      }
      func send(_ stroke: KeyStroke, ownsClipboard: () throws -> Void = {}) throws {
        try recheck()
        if route == "system" { try noPhysicalKeys([stroke.key]) }
        try ownsClipboard()
        postKey(stroke.down, to: target, route: route)
        effect["dispatch"] = "partial"
        effect["deliveredTo"] = "app"
        if stroke.key.flag.isEmpty { invalidateSelectedText() }
      }
      func gesture(_ keys: [MacKey], hold: Int, ownsClipboard: () throws -> Void = {}) async throws {
        var sequence = try KeySequence(keys, source: source, flags: heldFlags)
        func release() throws {
          try sequence.finish { try self.releaseTemporary($0, target: target, route: route) }
        }
        do {
          try sequence.start { try send($0, ownsClipboard: ownsClipboard) }
          let clock = ContinuousClock()
          let until = clock.now.advanced(by: .milliseconds(hold))
          while clock.now < until {
            try check()
            try await clock.sleep(until: min(until, clock.now.advanced(by: .milliseconds(20))))
            if clock.now < until { try windows.checkOwner(target) }
          }
        } catch {
          try release()
          throw error
        }
        try release()
        effect["dispatch"] = "sent"
      }

      switch method {
      case "down":
        guard let input = args[0] as? JSON, input.count == 1, let name = input["key"] as? String
        else { throw NativeError.invalid }
        let key = try MacKey.parse(name)
        let repeating = options["repeat"] as? Bool == true
        let stroke = try prepareDown(key, repeating: repeating, source: source, target: target, route: route)
        if repeating && route == "direct" { effect["path"] = "CGEvent.postToPid · repeated keyDown" }
        try send(stroke)
        if !repeating {
          retainKey(stroke, target: target, route: route, uncertain: false, receiver: initial.window)
        }
        effect["dispatch"] = "sent"

      case "pressKey":
        guard let text else { throw NativeError.invalid }
        let keys = try MacKey.chord(text)
        let hold = try inputInteger(options["holdMs"] ?? 8)
        guard hold >= 0 else { throw NativeError.invalid }
        try checkKeys(keys, route: route)
        try await gesture(keys, hold: hold)

      case "typeText":
        guard let text else { throw NativeError.invalid }
        guard !text.isEmpty else { return ["effect": effect] }
        guard heldFlags.isEmpty else { throw heldConflict }
        // A modifier would turn a Unicode packet into a shortcut. Check all
        // physical carriers before posting even the first character.
        try checkKeys(MacKey.carriers(text), route: route)
        var remaining = text[...]
        while let character = remaining.popFirst() {
          let (key, units) = MacKey.text(character)
          let stroke = try KeyStroke(key, source: source, flags: [], units: units)
          try send(stroke)
          try releaseTemporary(stroke, target: target, route: route)
          // Yield to AppKit after a complete pair, notably for Tab or Return
          // changing focus. The next character must revalidate the receiver.
          if !remaining.isEmpty { try await Task.sleep(for: .milliseconds(8)) }
        }
        effect["dispatch"] = "sent"

      case "paste":
        guard let text else { throw NativeError.invalid }
        guard heldFlags.isEmpty else { throw heldConflict }
        let content = try PasteContent(text, format: options["format"] as? String ?? "text")
        let key = try MacKey.pasteKey()
        let keys = [try MacKey.parse("cmd"), key]
        try checkKeys(keys, route: route)
        try recheck()
        let evidence = PasteEvidence(focus: initial.control, insertion: content.text)
        let transaction = MacClipboard(.general, requestID: requestID)
        clipboard = transaction
        try await transaction.paste(content, monitor: check, check: recheck, dispatch: { owned in
          try await gesture(keys, hold: 8) {
            guard try MacKey.pasteKey().code == key.code else {
              throw NativeError("interference", "Keyboard layout changed. Inspect the target before continuing.")
            }
            try owned()
          }
        }, confirmed: { evidence?.confirmed(initial.control) == true })
        effect["clipboard"] = transaction.outcome
        if let consumed = transaction.consumed { effect["consumed"] = consumed }
      default: throw NativeError.invalid
      }
      var result: JSON = ["effect": effect]
      if paste && clipboard?.consumed == nil {
        result["warnings"] = ["A clipboard reader requested data. Target consumption is unconfirmed. Inspect the target before continuing."]
      }
      return result
    } catch {
      if let clipboard {
        effect["clipboard"] = clipboard.outcome
        if let consumed = clipboard.consumed { effect["consumed"] = consumed }
      }
      let failure = (error as? NativeError) ?? .cancelled
      let dispatched = effect["dispatch"] as? String != "none"
      let context = dispatched ? "Input was submitted. Do not resend before checking the target. " : ""
      throw NativeError(failure.code, context + failure.message, meta: failure.meta).withEffect(effect)
    }
  }
}
