import AppKit

func inputInteger(_ value: Any?) throws -> Int {
  guard let number = value as? NSNumber, CFGetTypeID(number) == CFNumberGetTypeID(),
        abs(number.doubleValue) < 9_007_199_254_740_992, let integer = value as? Int else {
    throw NativeError("invalid_argument", "Coordinates, deltas and input durations require safe integers.")
  }
  return integer
}

private func pointerPair(_ value: Any?) throws -> PointerDelta {
  guard let pair = value as? [Any], pair.count == 2 else { throw NativeError.invalid }
  return try PointerDelta(x: inputInteger(pair[0]), y: inputInteger(pair[1]))
}

extension PointerDelta {
  static func scroll(_ axes: JSON, flags: CGEventFlags) throws -> PointerDelta {
    // Quartz's two axes are positive up and left. With Shift down, AppKit
    // redirects vertical scrolling horizontally and drops the other axis.
    guard axes.keys.allSatisfy({ $0 == "x" || $0 == "y" }) else { throw NativeError.invalid }
    let x = try inputInteger(axes["x"] ?? 0)
    let y = try inputInteger(axes["y"] ?? 0)
    guard x != 0 || y != 0 else { throw NativeError.invalid }
    guard y == 0 || !flags.contains(.maskShift) else {
      throw NativeError("input_conflict", "Release Shift before vertical scrolling on macOS.")
    }
    return PointerDelta(x: -x, y: -y)
  }
}

struct PointerHit {
  let point: CGPoint
  var element: AXUIElement?
  var explicitPoint = false

  static func coordinate(_ ref: JSON, bounds: CGRect, frame: Frame?) throws -> CGPoint {
    if let pixel = ref["pixel"] {
      guard ref["normalized"] == nil else { throw NativeError.invalid }
      guard let frame else {
        throw NativeError("stale_observation", "This observation has no image. Observe with screenshot enabled.")
      }
      let p = try pointerPair(pixel)
      guard (0..<frame.width).contains(p.x), (0..<frame.height).contains(p.y) else {
        throw NativeError("out_of_bounds", "Use a pixel inside the \(frame.width) × \(frame.height) image.")
      }
      return CGPoint(
        x: bounds.minX + frame.region.minX + (CGFloat(p.x) + 0.5) * frame.region.width / CGFloat(frame.width),
        y: bounds.minY + frame.region.minY + (CGFloat(p.y) + 0.5) * frame.region.height / CGFloat(frame.height))
    }
    let p = try pointerPair(ref["normalized"])
    guard (0...999).contains(p.x), (0...999).contains(p.y) else {
      throw NativeError("out_of_bounds", "Normalized window coordinates must be integers from 0 to 999.")
    }
    return CGPoint(x: bounds.minX + CGFloat(p.x) * bounds.width / 1000,
                   y: bounds.minY + CGFloat(p.y) * bounds.height / 1000)
  }

  @MainActor func checkSystemWindow(_ target: NativeTarget) throws {
    guard let id = target.windowID, let bounds = target.bounds else { throw NativeError.stale }
    try checkSystemWindow(id, bounds: bounds) {
      // AppKit knows which window accepts a click through input-transparent overlays.
      NSWindow.windowNumber(at: $0, belowWindowWithWindowNumber: 0)
    }
  }

  @MainActor func checkSystemWindow(_ id: CGWindowID, bounds: CGRect,
                              receiver: (NSPoint) -> Int) throws {
    guard bounds.contains(point) else {
      throw NativeError("out_of_bounds", "The hit is outside the selected window. Observe it again.")
    }
    let hit = receiver(PointerEvents.appKitPoint(point))
    guard hit == Int(id) else {
      let local = String(format: "(%.2f, %.2f)", point.x - bounds.minX, point.y - bounds.minY)
      let reason = hit > 0 ? "Another window receives" : "macOS cannot identify a receiver at"
      throw NativeError("obstructed", "\(reason) window point \(local). Check visibility and overlays.",
                        meta: ["interference": ["unknown"]])
    }
  }

  func checkControl(_ hit: AXUIElement?, in target: NativeTarget) throws {
    guard let element else { return }
    guard try axAttribute(element, kAXEnabledAttribute) as? Bool != false else {
      throw NativeError("not_actionable", "The selected control is disabled.")
    }
    // A button may expose a static text child at its hit point.
    var current = hit
    var seen = Set<AXUIElement>()
    while let node = current, axHasPID(node, target.pid), seen.insert(node).inserted {
      if CFEqual(node, element) { return }
      if let window = target.window, CFEqual(node, window) { break }
      current = axAsElement(try axAttribute(node, kAXParentAttribute))
    }
    throw NativeError("not_actionable", "The point no longer hits the selected control. Observe the window again.")
  }
}

extension Driver {
  fileprivate func pointerHit(_ value: Any, in target: NativeTarget) throws -> PointerHit {
    guard let ref = value as? JSON, let bounds = target.bounds, target.windowID != nil else {
      throw NativeError("target_required", "Select one identifiable window for pointer input.")
    }
    guard ref.count == 2, let id = ref["observationId"] as? String else { throw NativeError.invalid }
    if ref["index"] != nil {
      let element = try resolveElement(ref, in: target)
      let visible = try axBounds(element).intersection(bounds)
      guard !visible.isEmpty else {
        throw NativeError("not_actionable", "The control lies outside the selected window. Check computer.windows() for a separate popup. Verify focus and menu order before keyboard navigation.")
      }
      return PointerHit(point: CGPoint(x: visible.midX, y: visible.midY), element: element)
    }
    let geometry = try frame(id, in: target)
    return try PointerHit(point: PointerHit.coordinate(ref, bounds: bounds, frame: geometry), explicitPoint: true)
  }

  func resolvePoint(_ value: Any, in target: NativeTarget) throws -> CGPoint {
    try check()
    try windows.check(target)
    return try pointerHit(value, in: target).point
  }

  fileprivate func releasePointer(_ hold: PointerHold, target: NativeTarget,
                                  events: PointerEvents, flags: CGEventFlags,
                                  useCurrentPosition: Bool) throws {
    if events.system {
      guard !CGEventSource.buttonState(.hidSystemState, button: hold.button.native) else {
        throw NativeError("interference", "The user is holding the same button. Check held input before releasing.")
      }
      // A sample immediately after the final drag event can still reflect
      // its predecessor. A completed gesture owns the exact terminal point.
      if useCurrentPosition, let current = CGEvent(source: nil)?.location { hold.up.location = current }
    } else {
      try windows.checkOwner(target)
    }
    guard CGPreflightPostEventAccess() else {
      throw NativeError("permission_required", "Mouse release is uncertain. Check Accessibility and the held button.",
                        meta: ["requiredGrant": "accessibility"])
    }
    hold.up.flags = flags
    events.post(hold.up, pid: target.pid)
  }

  func pointer(_ method: String, _ args: [Any], target: NativeTarget) async throws -> JSON {
    guard let windowID = target.windowID, let bounds = target.bounds, target.window != nil else {
      // AX and WindowServer can publish a move on different frames. A
      // previously bound point has gone stale even during that interval.
      if target.window != nil, let ref = args.first as? JSON, let id = ref["observationId"] as? String,
         session.samples[id]?.target.windowID != nil {
        throw NativeError.stale
      }
      throw NativeError("target_required", "Select a window with confirmed native geometry before pointer input.")
    }
    let position = method == "scroll" || method == "drag" ? 2 : 1
    guard args.count == position || args.count == position + 1 else { throw NativeError.invalid }
    let options = args.count > position ? args[position] as? JSON : [:]
    guard let options, let route = (options["route"] ?? "direct") as? String,
          route == "direct" || route == "system" else { throw NativeError.invalid }
    let keys: Set<String>
    switch method {
    case "click": keys = ["route", "button", "modifiers", "count", "holdMs"]
    case "drag": keys = ["route", "button", "modifiers", "durationMs"]
    case "move", "scroll", "down": keys = ["route"]
    default: throw NativeError.invalid
    }
    guard keys.isSuperset(of: options.keys) else { throw NativeError.invalid }
    let events = try PointerEvents(windowID: windowID, bounds: bounds, system: route == "system",
                                   source: held.compactMap(\.pointer).first?.source)
    let gesture = PointerGesture(driver: self, target: target, events: events)
    do {
      try await gesture.run(method, args, options)
      return ["effect": gesture.effect("sent")]
    } catch {
      let failure = error as? NativeError ?? (error is CancellationError ? .cancelled :
        NativeError("native_error", "Mouse input failed. Check held input and the target before continuing."))
      if failure.meta["effect"] != nil { throw failure }
      throw failure.withEffect(gesture.effect(gesture.dispatch))
    }
  }
}

@MainActor private final class PointerGesture {
  let driver: Driver
  let target: NativeTarget
  let events: PointerEvents
  let wasForeground: Bool?
  var dispatch = "none"
  private var didPostPointer = false
  var requestMotion = false
  var relative = false

  init(driver: Driver, target: NativeTarget, events: PointerEvents) {
    self.driver = driver
    self.target = target
    self.events = events
    wasForeground = driver.windows.isForeground(target)
  }

  var route: String { events.system ? "system" : "direct" }
  var buttons: [PointerHold] { driver.held.compactMap(\.pointer) }
  var tick: Duration {
    // Pace a continuous path to display refresh. No path is precomputed and
    // waiting for a hold never blocks the input cancellation channel.
    let fps = NSScreen.main?.maximumFramesPerSecond ?? 60
    return .seconds(1 / Double(max(fps, 1)))
  }

  func effect(_ status: String) -> JSON {
    let path = events.system ? "CGEvent.post(cgSessionEventTap)" : "NSEvent(windowNumber) → CGEvent.postToPid"
    var result: JSON = [
      "via": route, "dispatch": status,
      "systemMotionRequested": requestMotion, "path": relative ? "\(path) · native mouse delta" : path,
    ]
    if didPostPointer { result["deliveredTo"] = "window" }
    if let wasForeground, let now = driver.windows.isForeground(target), wasForeground || now {
      result["foregroundChanged"] = wasForeground != now
    }
    return result
  }

  func checkReceiver() throws {
    try driver.check()
    try driver.windows.check(target)
    if events.system && driver.windows.isForeground(target) != true {
      throw NativeError("wrong_focus", "System input requires this window in front. Check focus before continuing.",
                        meta: ["interference": ["focus"]])
    }
    try driver.allowInput(target, route: route)
    for hold in driver.held where hold.pointer != nil {
      guard hold.target.bounds == target.bounds, hold.target.displays == target.displays,
            hold.target.windowID == target.windowID else {
        throw NativeError("stale_observation", "The held window moved. Release the button before continuing.",
                          meta: ["interference": ["geometry"]])
      }
    }
  }

  func validate(_ hit: PointerHit) throws {
    try checkReceiver()
    if events.system { try hit.checkSystemWindow(target) }
    let purpose: AXHitPurpose = events.system ? .system : hit.explicitPoint ? .directPoint : .control
    let control = try driver.hitTest(hit.point, in: target, purpose: purpose)
    try hit.checkControl(control, in: target)
    // An AX query may take time. Revalidate the selected surface before dispatch.
    try driver.windows.check(target)
    if events.system { try hit.checkSystemWindow(target) }
    try driver.check()
  }

  func checkButtons() throws {
    guard events.system else { return }
    try noPhysicalKeys([])
    for button in PointerButton.allCases {
      let own = buttons.contains { $0.button == button }
      let pressed = CGEventSource.buttonState(.combinedSessionState, button: button.native)
      let captured = pressed || CGEventSource.buttonState(events.source.sourceStateID, button: button.native)
      guard (own ? captured : !pressed),
            !CGEventSource.buttonState(.hidSystemState, button: button.native) else {
        throw NativeError("interference", "Mouse button state changed. Let the user finish and check held input.",
                          meta: ["interference": ["unknown"]])
      }
    }
  }

  func post(_ event: CGEvent) {
    events.post(event, pid: target.pid)
    didPostPointer = true
    dispatch = "partial"
    if event.type == .mouseMoved || event.type == .leftMouseDragged ||
        event.type == .rightMouseDragged || event.type == .otherMouseDragged {
      requestMotion = events.system && !relative
    }
  }

  func remember(_ hold: PointerHold, uncertain: Bool = false) {
    let target = target, events = events
    driver.recordDown(target: target, route: route, button: hold.button.rawValue,
                      uncertain: uncertain, pointer: hold) { [weak driver] in
      guard let driver else { throw NativeError.cancelled }
      try driver.releasePointer(hold, target: target, events: events, flags: driver.heldFlags,
                                useCurrentPosition: true)
    }
  }

  func move(_ hit: PointerHit) throws {
    try validate(hit)
    try checkButtons()
    if let hold = buttons.first {
      post(try hold.prepareDrag(to: hit.point, flags: driver.heldFlags, events: events))
    } else {
      post(try events.mouse(.mouseMoved, at: hit.point, flags: driver.heldFlags))
    }
  }

  func motion(_ value: Any) async throws {
    let total = try pointerPair(value)
    guard Int32(exactly: total.x) != nil, Int32(exactly: total.y) != nil else {
      throw NativeError("out_of_bounds", "Relative motion requires signed Int32 deltas.")
    }
    relative = true
    for delta in total.segments {
      try checkReceiver()
      try checkButtons()
      let held = buttons.first
      let point: CGPoint
      if events.system {
        // A system drag is captured by the verified down window. A locked
        // cursor may be stationary or outside it. With no owned capture only
        // the actual mouse-hit window establishes the system receiver.
        guard let current = CGEvent(source: nil)?.location ?? held?.anchor else {
          throw NativeError("incomplete", "Cannot confirm the system pointer receiver.")
        }
        if held == nil { try PointerHit(point: current).checkSystemWindow(target) }
        point = current
      } else {
        // A window-directed event needs an anchor even for delta-only input.
        point = held?.anchor ?? CGPoint(x: events.bounds.midX, y: events.bounds.midY)
      }
      try driver.check()
      if let held {
        post(try held.prepareDrag(to: point, flags: driver.heldFlags, events: events, delta: delta))
      } else {
        post(try events.mouse(.mouseMoved, at: point, flags: driver.heldFlags, delta: delta))
      }
      await Task.yield()
    }
  }

  func down(_ button: PointerButton) throws {
    guard !buttons.contains(where: { $0.button == button }) else {
      throw NativeError("input_conflict", "This button is already down. Release it first.")
    }
    try checkReceiver()
    let current = CGEvent(source: nil)?.location
    let point: CGPoint
    if let captured = buttons.first {
      point = events.system ? current ?? captured.last : captured.last
    } else {
      guard let current else {
        throw NativeError("incomplete", "Cannot confirm a pointer receiver. Move to the selected window first.")
      }
      point = current
      try validate(PointerHit(point: point))
      guard CGEvent(source: nil)?.location == current else {
        throw NativeError("interference", "The pointer moved. Check its position before pressing a button.",
                          meta: ["interference": ["unknown"]])
      }
    }
    let hold = try PointerHold(button, at: point, count: 1, flags: driver.heldFlags, events: events)
    try checkButtons()
    try driver.check()
    post(hold.down)
    remember(hold)
    driver.invalidateSelectedText()
  }

  func scroll(_ value: Any, at hit: PointerHit) async throws {
    guard let axes = value as? JSON else { throw NativeError.invalid }
    let native = try PointerDelta.scroll(axes, flags: driver.heldFlags)
    try move(hit)
    try await Task.sleep(for: tick)
    for delta in native.segments {
      try validate(hit)
      try checkButtons()
      post(try events.wheel(at: hit.point, nativeDelta: delta, flags: driver.heldFlags))
      await Task.yield()
    }
  }

  func track(_ hold: PointerHold, to end: PointerHit?, flags: CGEventFlags,
             duration: Duration) async throws {
    let start = ContinuousClock.now
    let finish = start.advanced(by: duration)
    let cadence = tick
    repeat {
      try await Task.sleep(until: min(finish, ContinuousClock.now.advanced(by: cadence)), clock: .continuous)
      let now = ContinuousClock.now
      if let end {
        let fraction = min(1, start.duration(to: now) / duration)
        let point = CGPoint(x: hold.anchor.x + (end.point.x - hold.anchor.x) * fraction,
                            y: hold.anchor.y + (end.point.y - hold.anchor.y) * fraction)
        try validate(now >= finish ? end : PointerHit(point: point, explicitPoint: end.explicitPoint))
        post(try hold.prepareDrag(to: point, flags: flags, events: events))
      } else {
        try checkReceiver()
      }
      if now >= finish { return }
    } while true
  }

  func press(_ button: PointerButton, from start: PointerHit, to end: PointerHit?,
             options: JSON) async throws {
    let count = try inputInteger(options["count"] ?? 1)
    guard count == 1 || (count == 2 && button == .left && end == nil),
          let names = (options["modifiers"] ?? [String]()) as? [String] else {
      throw NativeError.invalid
    }
    let duration: Duration
    if let time = options[end == nil ? "holdMs" : "durationMs"] {
      let ms = try inputInteger(time)
      guard end == nil ? ms >= 0 : ms > 0 else { throw NativeError.invalid }
      duration = .milliseconds(ms)
    } else {
      duration = end == nil ? tick : .seconds(NSEvent.doubleClickInterval)
    }
    try validate(start)
    if let end { try validate(end) }
    try checkButtons()
    let modifiers = try driver.pressModifiers(names, target: target, route: route)
    if events.system && !names.isEmpty { dispatch = "partial" }
    do {
      try validate(start)
      try checkButtons()
      post(try events.mouse(.mouseMoved, at: start.point, flags: modifiers.flags))
      for index in 1...count {
        try await Task.sleep(for: tick)
        let hold = try PointerHold(button, at: start.point, count: index, flags: modifiers.flags, events: events)
        try validate(start)
        try checkButtons()
        try await hold.perform(post: post) {
          driver.invalidateSelectedText()
          try await track(hold, to: end, flags: modifiers.flags, duration: duration)
        } release: { interrupted in
          do {
            try driver.releasePointer(hold, target: target, events: events, flags: modifiers.flags,
                                      useCurrentPosition: interrupted)
          } catch {
            remember(hold, uncertain: true)
            throw error
          }
        }
      }
    } catch {
      try modifiers.release()
      throw error
    }
    try modifiers.release()
  }

  func run(_ method: String, _ args: [Any], _ options: JSON) async throws {
    try checkReceiver()
    guard CGPreflightPostEventAccess() else {
      throw NativeError("permission_required", "Enable Accessibility before sending mouse input.",
                        meta: ["requiredGrant": "accessibility"])
    }
    if method == "move" {
      if let point = args[0] as? JSON, let by = point["by"] {
        guard point.count == 1 else { throw NativeError.invalid }
        return try await motion(by)
      }
      return try move(driver.pointerHit(args[0], in: target))
    }
    if method == "down" {
      guard let input = args[0] as? JSON, input.count == 1, let name = input["button"] as? String,
            let button = PointerButton(rawValue: name) else { throw NativeError.invalid }
      return try down(button)
    }
    guard buttons.isEmpty else {
      throw NativeError("input_conflict", "Release held buttons before a separate click, scroll or drag.")
    }
    let hit = try driver.pointerHit(args[0], in: target)
    if method == "scroll" { return try await scroll(args[1], at: hit) }
    guard method == "click" || method == "drag", let name = (options["button"] ?? "left") as? String,
          let button = PointerButton(rawValue: name) else { throw NativeError.invalid }
    let end = method == "drag" ? try driver.pointerHit(args[1], in: target) : nil
    try await press(button, from: hit, to: end, options: options)
  }
}
