import AppKit

// Exercise the real AppKit and Quartz encoders without posting to the desktop.
@MainActor func testPointer() async throws {
  try testPopupReceiver()
  let bounds = CGRect(x: -1200, y: -50, width: 800, height: 500)
  let frame: Frame = (100, 50, CGRect(x: 100, y: 25, width: 200, height: 100))
  let first = try PointerHit.coordinate(["pixel": [0, 0]], bounds: bounds, frame: frame)
  let last = try PointerHit.coordinate(["pixel": [99, 49]], bounds: bounds, frame: frame)
  precondition(first == CGPoint(x: -1099, y: -24))
  precondition(last == CGPoint(x: -901, y: 74))
  let midpoint = try PointerHit.coordinate(["normalized": [500, 500]], bounds: bounds, frame: frame)
  precondition(midpoint == CGPoint(x: bounds.midX, y: bounds.midY))
  let nearEdge = try PointerHit.coordinate(["normalized": [999, 999]], bounds: bounds, frame: nil)
  precondition(bounds.contains(nearEdge) && nearEdge.x > last.x && nearEdge.y > last.y)
  // A visible system drag origin says nothing about the drop point. Recheck each
  // point in native screen space even on a display with a negative origin.
  let height = CGDisplayBounds(CGMainDisplayID()).height
  let drop = CGRect(x: last.x - 2, y: height - last.y - 2, width: 4, height: 4)
  var overlay = false
  func receiver(_ p: NSPoint) -> Int {
    let window = CGRect(x: bounds.minX, y: height - bounds.maxY,
                        width: bounds.width, height: bounds.height)
    guard window.contains(p) else { return 0 }
    return overlay && drop.contains(p) ? 27 : 12
  }
  try PointerHit(point: last).checkSystemWindow(12, bounds: bounds, receiver: receiver)
  overlay = true
  try PointerHit(point: first).checkSystemWindow(12, bounds: bounds, receiver: receiver)
  do {
    try PointerHit(point: last).checkSystemWindow(12, bounds: bounds, receiver: receiver)
    preconditionFailure("The destination became covered")
  } catch let issue as NativeError { precondition(issue.code == "obstructed") }
  for invalid: JSON in [
    ["pixel": [0, 50]], ["pixel": [100, 49]], ["normalized": [-1, 500]], ["normalized": [5, 1000]],
    ["pixel": [1.2, 3.0]], ["normalized": [true, false]], ["pixel": [1, 1], "normalized": [1, 1]],
  ] {
    do {
      _ = try PointerHit.coordinate(invalid, bounds: bounds, frame: frame)
      preconditionFailure("Unexpected coordinate repair")
    } catch let issue as NativeError {
      precondition(["out_of_bounds", "invalid_argument"].contains(issue.code))
    }
  }
  do {
    _ = try PointerHit.coordinate(["pixel": [0, 0]], bounds: bounds, frame: nil)
    preconditionFailure("Accepted a pixel without a screenshot")
  } catch let issue as NativeError { precondition(issue.code == "stale_observation") }

  let total = PointerDelta(x: Int(Int32.max), y: Int(Int32.min))
  let sum = total.segments.reduce(PointerDelta(x: 0, y: 0)) { sum, segment in
    precondition(Int16(exactly: segment.x) != nil && Int16(exactly: segment.y) != nil)
    return PointerDelta(x: sum.x + segment.x, y: sum.y + segment.y)
  }
  precondition(sum == total)
  let flags: CGEventFlags = [.maskShift, .maskCommand, .maskAlternate, .maskControl, .maskSecondaryFn]
  for system in [false, true] {
    let events = try PointerEvents(windowID: 77331, bounds: bounds, system: system)
    let local = CGPoint(x: first.x - bounds.minX, y: first.y - bounds.minY)
    let expected = system ? first : local
    let movement = try events.mouse(.mouseMoved, at: first, flags: flags,
                                    delta: PointerDelta(x: 32767, y: -32768))
    precondition(movement.location == expected)
    precondition(movement.getIntegerValueField(.mouseEventClickState) == 0)
    precondition(NSEvent(cgEvent: movement)?.deltaX == 32767)
    precondition(NSEvent(cgEvent: movement)?.deltaY == -32768)
    if !system { precondition(NSEvent(cgEvent: movement)?.windowNumber == Int(events.windowID)) }

    do {
      _ = try PointerDelta.scroll(["x": 8, "y": -12], flags: flags)
      preconditionFailure("Accepted vertical scrolling while Shift redirects the native wheel")
    } catch let issue as NativeError { precondition(issue.code == "input_conflict") }
    let wheelFlags = flags.subtracting(.maskShift)
    let native = try PointerDelta.scroll(["x": 8, "y": -12], flags: wheelFlags)
    let wheel = try events.wheel(at: first, nativeDelta: native, flags: wheelFlags)
    precondition(wheel.type == .scrollWheel && wheel.location == expected)
    precondition(wheel.getIntegerValueField(.scrollWheelEventIsContinuous) == 0)
    precondition(NSEvent(cgEvent: wheel)?.scrollingDeltaX == -8)
    precondition(NSEvent(cgEvent: wheel)?.scrollingDeltaY == 12)
    if !system { precondition(NSEvent(cgEvent: wheel)?.windowNumber == Int(events.windowID)) }

    for button in PointerButton.allCases {
      let count = button == .left ? 2 : 1
      let click = try PointerHold(button, at: first, count: count, flags: flags, events: events)
      for event in [click.down, click.up] {
        precondition(event.flags == flags && event.location == expected)
        precondition(event.getIntegerValueField(.mouseEventNumber) == click.number)
        precondition(event.getIntegerValueField(.mouseEventButtonNumber) == Int64(button.native.rawValue))
        precondition(event.getIntegerValueField(.mouseEventClickState) == count)
      }
      var pair = [CGEvent]()
      try await click.perform(post: { pair.append($0) }, track: {}) { interrupted in
        precondition(!interrupted)
        pair.append(click.up)
      }
      precondition(pair.map(\.type) == [button.types.down, button.types.up])
      let hold = try PointerHold(button, at: first, count: 1, flags: flags, events: events)
      let original = hold.up
      let motion = try hold.prepareDrag(to: first, flags: flags, events: events,
                                        delta: PointerDelta(x: -1, y: 20))
      precondition(hold.anchor == first && hold.up === original)
      precondition(motion.type == button.types.drag && motion.location == expected)
      precondition(motion.getIntegerValueField(.mouseEventNumber) == hold.number)
      precondition(motion.getIntegerValueField(.mouseEventDeltaY) == 20)
      var sent = [CGEvent]()
      do {
        try await hold.perform(post: { sent.append($0) }) {
          sent.append(try hold.prepareDrag(to: last, flags: flags, events: events))
          throw CancellationError()
        } release: { interrupted in
          precondition(interrupted)
          sent.append(hold.up)
        }
        preconditionFailure("Cancellation was ignored")
      } catch is CancellationError {}
      precondition(sent.map(\.type) == [button.types.down, button.types.drag, button.types.up])
      precondition(sent[2] !== original && sent[2].location == sent[1].location)
      precondition(hold.last == last && hold.anchor == first)
      precondition(sent.allSatisfy { $0.getIntegerValueField(.mouseEventNumber) == hold.number })
    }
  }
}

// Inert AX objects stand in for the same row reached through the opener's
// AXParent chain and through the popup's AXChildren, and an unrelated row.
private func testPopupReceiver() throws {
  let row = AXUIElementCreateApplication(getpid())
  let other = AXUIElementCreateApplication(getppid())
  let bounds = CGRect(x: 578, y: 664, width: 663, height: 190)
  let popup = WindowSurface(id: 22, bounds: bounds, title: nil, visible: true, layer: 24)
  func accepts(_ purpose: AXHitPurpose, local: AXUIElement? = nil, secure: Bool = false,
               surfaces: [WindowSurface]? = nil) throws -> Bool {
    try purpose.acceptsPopup(
      hit: row, localHit: local ?? row, secure: secure, windowID: popup.id,
      bounds: bounds, surfaces: { surfaces ?? [popup] })
  }
  let allowed = try accepts(.directPoint)
  let sibling = try accepts(.directPoint, local: other)
  let control = try accepts(.control)
  let system = try accepts(.system)
  precondition(allowed && !sibling && !control && !system)
  do {
    _ = try accepts(.directPoint, secure: true)
    preconditionFailure("Protected popup row was accepted")
  } catch let issue as NativeError { precondition(issue.code == "secure_input") }
  for stale in [
    [],
    [WindowSurface(id: 23, bounds: bounds, title: nil, visible: true, layer: 24)],
    [WindowSurface(id: 22, bounds: bounds, title: nil, visible: false, layer: 24)],
    [WindowSurface(id: 22, bounds: bounds.offsetBy(dx: 1, dy: 0), title: nil, visible: true, layer: 24)],
  ] {
    do {
      _ = try accepts(.directPoint, surfaces: stale)
      preconditionFailure("Popup disappeared, moved or was replaced")
    } catch let issue as NativeError { precondition(issue.code == "stale_observation") }
  }
}
