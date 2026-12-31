import AppKit

enum PointerButton: String, CaseIterable {
  case left, right, middle

  var native: CGMouseButton {
    switch self {
    case .left: return .left
    case .right: return .right
    case .middle: return .center
    }
  }

  var types: (down: CGEventType, drag: CGEventType, up: CGEventType) {
    switch self {
    case .left: return (.leftMouseDown, .leftMouseDragged, .leftMouseUp)
    case .right: return (.rightMouseDown, .rightMouseDragged, .rightMouseUp)
    case .middle: return (.otherMouseDown, .otherMouseDragged, .otherMouseUp)
    }
  }
}

struct PointerDelta: Equatable {
  let x: Int
  let y: Int

  // Quartz can accept Int32 arguments but AppKit reads signed 16-bit mouse and
  // wheel deltas. Distribute the exact total across events without materializing
  // a path. The caller checks cancellation and ownership between events.
  var segments: some Sequence<PointerDelta> {
    func count(_ value: Int) -> Int {
      let span = value < 0 ? -Int(Int16.min) : Int(Int16.max)
      return (abs(value) + span - 1) / span
    }
    let steps = max(1, count(x), count(y))
    return (0..<steps).lazy.map { step in
      func part(_ value: Int) -> Int {
        let (base, remainder) = value.quotientAndRemainder(dividingBy: steps)
        return base + (step < abs(remainder) ? remainder.signum() : 0)
      }
      return PointerDelta(x: part(x), y: part(y))
    }
  }
}

// AppKit owns the window envelope. Quartz owns the button, motion, line-wheel
// encoding and posting. Only system events use a global Quartz location.
@MainActor struct PointerEvents {
  let windowID: CGWindowID
  let bounds: CGRect
  let system: Bool
  let source: CGEventSource

  init(windowID: CGWindowID, bounds: CGRect, system: Bool, source: CGEventSource? = nil) throws {
    guard let source = source ?? CGEventSource(stateID: .privateState) else {
      throw NativeError("native_error", "macOS could not create a private pointer event source.")
    }
    self.windowID = windowID
    self.bounds = bounds
    self.system = system
    self.source = source
    source.localEventsSuppressionInterval = 0
  }

  static func appKitPoint(_ quartz: CGPoint) -> NSPoint {
    NSPoint(x: quartz.x, y: CGDisplayBounds(CGMainDisplayID()).height - quartz.y)
  }

  func mouse(_ type: CGEventType, at point: CGPoint, flags: CGEventFlags,
             button: PointerButton = .left, number: Int64 = 0, count: Int = 1,
             delta: PointerDelta? = nil) throws -> CGEvent {
    let event: CGEvent?
    let clicks = type == .mouseMoved ? 0 : count
    if system {
      event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point,
                      mouseButton: button.native)
    } else {
      // For a foreign window AppKit flips around the main display, not the
      // window height. Reassigning event.location here would lose the local hit.
      let local = CGPoint(x: point.x - bounds.minX, y: point.y - bounds.minY)
      guard let kind = NSEvent.EventType(rawValue: UInt(type.rawValue)) else {
        throw NativeError("native_error", "Cannot represent this AppKit mouse event.")
      }
      event = NSEvent.mouseEvent(
        with: kind, location: Self.appKitPoint(local),
        modifierFlags: NSEvent.ModifierFlags(rawValue: UInt(flags.rawValue)),
        timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: Int(windowID),
        context: nil, eventNumber: Int(number), clickCount: clicks,
        pressure: type == button.types.down || type == button.types.drag ? 1 : 0
      )?.cgEvent
      event?.setSource(source)
      event?.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(windowID))
      event?.setIntegerValueField(
        .mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(windowID))
    }
    guard let event else {
      throw NativeError("native_error", "macOS could not create a mouse event.")
    }
    event.flags = flags
    event.setIntegerValueField(.mouseEventNumber, value: number)
    event.setIntegerValueField(.mouseEventButtonNumber, value: Int64(button.native.rawValue))
    event.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
    if let delta {
      event.setIntegerValueField(.mouseEventDeltaX, value: Int64(delta.x))
      event.setIntegerValueField(.mouseEventDeltaY, value: Int64(delta.y))
      event.setIntegerValueField(.eventUnacceleratedPointerMovementX, value: Int64(delta.x))
      event.setIntegerValueField(.eventUnacceleratedPointerMovementY, value: Int64(delta.y))
      guard event.getIntegerValueField(.mouseEventDeltaX) == delta.x,
            event.getIntegerValueField(.mouseEventDeltaY) == delta.y else {
        throw NativeError("out_of_bounds", "The native pointer delta cannot be encoded exactly.")
      }
    }
    return event
  }

  func wheel(at point: CGPoint, nativeDelta: PointerDelta, flags: CGEventFlags) throws -> CGEvent {
    guard let x = Int32(exactly: nativeDelta.x), let y = Int32(exactly: nativeDelta.y),
          let wheel = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2,
                              wheel1: y, wheel2: x, wheel3: 0),
          wheel.getIntegerValueField(.scrollWheelEventDeltaAxis1) == y,
          wheel.getIntegerValueField(.scrollWheelEventDeltaAxis2) == x else {
      throw NativeError("native_error", "macOS could not encode the requested line deltas.")
    }
    if system {
      wheel.flags = flags
      wheel.location = point
      return wheel
    }
    // NSEvent has no scroll constructor with a target window. Keep its window
    // and local coordinates while carrying Quartz's line and pixel conversion.
    let event = try mouse(.mouseMoved, at: point, flags: flags)
    event.type = .scrollWheel
    for field: CGEventField in [
      .scrollWheelEventIsContinuous, .scrollWheelEventDeltaAxis1, .scrollWheelEventDeltaAxis2,
      .scrollWheelEventFixedPtDeltaAxis1, .scrollWheelEventFixedPtDeltaAxis2,
      .scrollWheelEventPointDeltaAxis1, .scrollWheelEventPointDeltaAxis2,
    ] {
      event.setIntegerValueField(field, value: wheel.getIntegerValueField(field))
    }
    return event
  }

  func post(_ event: CGEvent, pid: pid_t) {
    event.timestamp = DispatchTime.now().uptimeNanoseconds
    if system {
      event.post(tap: .cgSessionEventTap)
    } else {
      event.postToPid(pid)
    }
  }
}

@MainActor final class PointerHold {
  let button: PointerButton
  let source: CGEventSource
  let down: CGEvent
  let anchor: CGPoint
  private(set) var last: CGPoint
  private(set) var up: CGEvent
  var number: Int64 { down.getIntegerValueField(.mouseEventNumber) }

  // Native event sequence number pairs mouseDown, mouseDragged and mouseUp.
  private static var eventNumber: UInt16 = 0

  init(_ button: PointerButton, at point: CGPoint, count: Int,
       flags: CGEventFlags, events: PointerEvents) throws {
    self.button = button
    source = events.source
    anchor = point
    last = point
    Self.eventNumber &+= 1
    let number = Int64(Self.eventNumber)
    down = try events.mouse(button.types.down, at: point, flags: flags,
                            button: button, number: number, count: count)
    up = try events.mouse(button.types.up, at: point, flags: flags,
                          button: button, number: number, count: count)
  }

  // Prepare the paired release before moving. No lookup or new event is
  // required to clean up after cancellation, even if geometry has gone stale.
  func prepareDrag(to point: CGPoint, flags: CGEventFlags, events: PointerEvents,
                   delta: PointerDelta? = nil) throws -> CGEvent {
    let motion = delta ?? PointerDelta(x: Int(point.x.rounded() - last.x.rounded()),
                                      y: Int(point.y.rounded() - last.y.rounded()))
    let event = try events.mouse(button.types.drag, at: point, flags: flags,
                                 button: button, number: number, delta: motion)
    if point != last {
      up = try events.mouse(button.types.up, at: point, flags: flags, button: button, number: number)
      last = point
    }
    return event
  }

  func perform(post: (CGEvent) -> Void, track: () async throws -> Void,
               release: (_ interrupted: Bool) throws -> Void) async throws {
    post(down)
    do {
      try await track()
    } catch {
      try release(true)
      throw error
    }
    try release(false)
  }
}
