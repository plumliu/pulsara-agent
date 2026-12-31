import AppKit

@main struct ComputerTests {
  @MainActor static func main() async throws {
    try await testWindows()
    try testAX()
    try testSemanticParameters()
    try await testKeyboard()
    try await testPointer()
    try await testOwnership()
    print("macOS computer-use tests passed")
  }

  // Inert local objects and closures test ownership, ordering and uncertain
  // releases. No OS event is posted and no app content is queried here.
  @MainActor static func testOwnership() async throws {
    let driver = Driver()
    let first = "session:aaaaaaaaaaaaaaaaaaaaaaaaaa"
    let other = "session:bbbbbbbbbbbbbbbbbbbbbbbbba"
    let a = "cell:aaaaaaaaaaaaaaaaaaaaaaaaaa"
    let b = "cell:bbbbbbbbbbbbbbbbbbbbbbbbba"
    let id = "observation:aaaaaaaaaaaaaaaaaaaaaaaaaa"
    func command(_ method: String, _ data: JSON = [:], session: String, cell: String = a) throws
      -> Command
    {
      try Command([
        "sessionId": session, "cellId": cell, "method": method, "data": data,
        "requestId": "request:aaaaaaaaaaaaaaaaaaaaaaaaaa",
        "callId": "call:aaaaaaaaaaaaaaaaaaaaaaaaaa",
      ])
    }
    // While another app receives mouse and keyboard events, a background
    // command does not depend on either HID stream. System gestures do.
    var keys: UInt32 = 0, moves: UInt32 = 0
    func count(_ type: CGEventType) -> UInt32 {
      switch type {
      case .keyDown: return keys
      case .mouseMoved: return moves
      default: return 0
      }
    }
    func activity(_ name: String, _ options: JSON = [:]) throws -> SystemInputActivity? {
      try SystemInputActivity(command(name, ["options": options], session: first), count: count)
    }
    let background = try ["invoke","setValue","pressKey","typeText","click","drag","down","paste","up","releaseAll"]
      .map { try activity($0, ["route": "direct"]) }
    let window = try activity("activate")
    let system = try activity("drag", ["route": "system"])
    func expectInterruption(_ activity: SystemInputActivity?) throws {
      do {
        try activity?.check(count: count)
        preconditionFailure("Shared resource conflict went undetected")
      } catch let error as NativeError { precondition(error.code == "interference") }
    }
    moves += 1
    try window?.check(count: count)
    try expectInterruption(system)
    keys += 1
    try expectInterruption(window)
    for sample in background { try sample?.check(count: count) }

    let target = NativeTarget(
      app: .current, appAX: AXUIElementCreateApplication(getpid()), window: nil,
      windowID: nil, bounds: nil,
      identity: [
        "target": [
          "kind": "DESKTOP_APP", "instanceId": "desktop-instance:aaaaaaaaaaaaaaaaaaaaaaaaaa",
        ]
      ], displays: [])
    var order: [String] = []
    _ = try await driver.run(command("forget", ["observationIds": []], session: first))
    driver.session.samples[id] = Snapshot(target: target, tree: nil, image: nil)
    driver.recordDown(target: target, route: "direct", key: "shift", flags: .maskShift) {
      order.append("shift")
    }
    _ = try await driver.run(command("forget", ["observationIds": [id]], session: other))
    precondition(driver.session.samples[id] == nil)
    let foreign = try await driver.run(command("up", ["input": ["key": "shift"]], session: other))
    precondition(foreign["ok"] as? Bool == true && order.isEmpty)
    let untouched = foreign["effect"] as! JSON
    precondition(untouched["dispatch"] as? String == "none" && (untouched["released"] as! [JSON]).isEmpty)
    precondition(driver.held.count == 1 && driver.held.first?.owner == first)
    precondition((foreign["held"] as? [JSON])?.isEmpty == true)
    let waiting = try command("actionSchema", ["name": "AXPress"], session: other)
    let cancelled = Task { @MainActor in await driver.run(waiting) }
    cancelled.cancel()
    let result = await cancelled.value
    precondition((result["error"] as? JSON)?["code"] as? String == "cancelled")
    precondition(order.isEmpty && driver.held.count == 1)
    do {
      try driver.allowInput(target, route: "direct")
      preconditionFailure("Another session could use a held modifier")
    } catch let error as NativeError { precondition(error.code == "input_conflict") }
    _ = try await driver.run(command("forget", ["observationIds": []], session: first, cell: b))
    precondition(driver.session.samples[id] != nil)
    try driver.allowInput(target, route: "direct")
    do {
      try driver.allowInput(target, route: "system")
      preconditionFailure("Route changed during explicit down")
    } catch let error as NativeError { precondition(error.code == "input_conflict") }
    driver.recordDown(target: target, route: "direct", key: "A") { order.append("A") }
    driver.recordDown(target: target, route: "direct", key: "B") { order.append("B") }
    let cleaned = try await driver.run(
      command("releaseAll", ["onlyCell": true], session: first, cell: b))
    precondition(cleaned["ok"] as? Bool == true && order == ["B", "A"])
    let repeated = try await driver.run(command("up", ["input": ["key": "A"]], session: first))
    precondition(repeated["ok"] as? Bool == true && order == ["B", "A"])
    precondition((repeated["effect"] as? JSON)?["dispatch"] as? String == "none")
    precondition(driver.held.count == 1 && driver.heldFlags == .maskShift)
    let mixed = try await driver.run(
      command("up", ["input": ["key": "shift", "button": "left"]], session: first))
    precondition((mixed["error"] as? JSON)?["code"] as? String == "invalid_argument")
    precondition(driver.heldFlags == .maskShift)
    var available = false
    driver.recordDown(target: target, route: "direct", key: "C") {
      if !available { throw NativeError.stale }
      order.append("C")
    }
    let failed = try await driver.run(command("releaseAll", session: first))
    precondition(failed["ok"] as? Bool == false && order == ["B", "A", "shift"])
    precondition((failed["effect"] as? JSON)?["dispatch"] as? String == "partial")
    precondition(driver.held.count == 1 && driver.held.first?.uncertain == true)
    available = true
    let closed = try await driver.run(command("closeSession", session: first))
    precondition(closed["ok"] as? Bool == true && driver.held.isEmpty && order.last == "C")
    precondition(driver.session.samples.isEmpty)
    driver.recordDown(target: target, route: "direct", key: "D") { order.append("D") }
    driver.shutdown()
    precondition(order.last == "D" && driver.held.isEmpty)
  }
}
