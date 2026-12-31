import AppKit
import Carbon.HIToolbox

@MainActor func testKeyboard() async throws {
  // Exercise Quartz encoding and actual pasteboard promises, with no event
  // posting, no AX target, and no access to the user's general pasteboard.
  let keys = MacKey.keys + MacKey.modifiers
  precondition(Set(keys.map(\.code)).count == keys.count)
  for key in keys {
    let parsed = try MacKey.parse(key.name.uppercased())
    precondition(parsed.name == key.name && parsed.physicalCode == key.code)
  }
  let plus = try MacKey.parse("plus")
  precondition(plus.code == kVK_ANSI_KeypadPlus)
  let submit = try MacKey.chord("primary+ReTurn")
  precondition(submit.map(\.name) == ["cmd", "Enter"] && submit.last?.code == CGKeyCode(kVK_Return))
  let keypad = try MacKey.parse("NumpadEnter")
  precondition(keypad.code == kVK_ANSI_KeypadEnter)
  for invalid in ["", "x+y", "a+", "+a", "cmd++v", "shift+SHIFT+a", "primary+cmd+x",
                  "ctrl+alt", "win+a", "Ｋ", "K", " control+v", "command+x", "cmd+v+a"] {
    do {
      _ = try MacKey.chord(invalid)
      preconditionFailure("Invalid macOS chord accepted: \(invalid)")
    } catch is NativeError {}
  }
  let chord = try MacKey.chord("PRIMARY+Shift+V")
  precondition(chord.map(\.name) == ["cmd", "shift", "V"])
  let source = CGEventSource(stateID: .privateState)!
  var sequence = try KeySequence(chord, source: source, flags: .maskAlternate)
  var events: [String] = []
  try sequence.start { stroke in
    precondition(stroke.down.type == (stroke.key.flag.isEmpty ? .keyDown : .flagsChanged))
    events.append("+" + stroke.key.name)
  }
  precondition(sequence.strokes.last?.down.flags == [.maskCommand, .maskShift, .maskAlternate])
  try sequence.finish { stroke in events.append("-" + stroke.key.name) }
  precondition(sequence.strokes.first?.up.flags == .maskAlternate)
  precondition(events == ["+cmd", "+shift", "+V", "-V", "-shift", "-cmd"])
  events.removeAll()
  do {
    try sequence.start { stroke in
      if stroke.key.name == "V" { throw NativeError.cancelled }
      events.append("+" + stroke.key.name)
    }
    preconditionFailure("Interrupted gesture completed")
  } catch let error as NativeError { precondition(error.code == "cancelled") }
  do {
    try sequence.finish { stroke in
      events.append("-" + stroke.key.name)
      if stroke.key.name == "shift" { throw NativeError.stale }
    }
    preconditionFailure("Failed release was lost")
  } catch let error as NativeError { precondition(error.code == "stale_observation") }
  try sequence.finish { _ in preconditionFailure("Released a key twice") }
  precondition(events == ["+cmd", "+shift", "-shift", "-cmd"])

  let payloads = "春e\u{301}👩🏽‍💻\t\r\n\n\r".map(MacKey.text)
  precondition(payloads.map { $0.key.name } == ["Unicode", "Unicode", "Unicode", "Tab", "Enter", "Enter", "Enter"])
  precondition(MacKey.carriers("\r\n\t").map(\.name) == ["Tab", "Enter"])
  precondition(MacKey.carriers("春🌙a").allSatisfy { $0.physicalCode == nil })
  for (key, units) in payloads where !units.isEmpty {
    let stroke = try KeyStroke(key, source: source, flags: [], units: units)
    precondition(NSEvent(cgEvent: stroke.down)?.characters?.utf16.elementsEqual(units) == true)
    for event in [stroke.down, stroke.up] {
      precondition(NSEvent(cgEvent: event)?.keyCode == CGKeyCode.max)
      var actual = [UniChar](repeating: 0, count: units.count), count = 0
      event.keyboardGetUnicodeString(maxStringLength: actual.count, actualStringLength: &count, unicodeString: &actual)
      precondition(count == units.count && actual == units)
    }
  }

  let range = NSRange(location: 1, length: 2)
  let readback = PasteEvidence(value: "a😃b", selection: range, insertion: "春")
  precondition(readback?.expected == "a春b")
  precondition(PasteEvidence(value: "a😃b", selection: range, insertion: "😃") == nil)
  precondition(PasteEvidence(value: "a😃b", selection: NSRange(location: 2, length: 0), insertion: "x") == nil)
  try testKeyReceiverAndRepeat(source)
  try await testPrivatePasteboard()
}

@MainActor private func testKeyReceiverAndRepeat(_ source: CGEventSource) throws {
  func reject(_ code: String, _ action: () throws -> Void) {
    do {
      try action()
      preconditionFailure("Expected \(code)")
    } catch let error as NativeError { precondition(error.code == code) }
    catch { preconditionFailure("Unexpected error") }
  }
  let driver = Driver()
  let a = AXUIElementCreateApplication(getpid())
  let b = AXUIElementCreateSystemWide()
  let target = NativeTarget(app: .current, appAX: a, window: nil, windowID: nil,
                            bounds: nil, identity: [:], displays: [])
  let key = try MacKey.parse("x")
  func prepare(_ repeating: Bool, route: String = "direct") throws -> KeyStroke {
    try driver.prepareDown(key, repeating: repeating, source: source, target: target, route: route)
  }
  reject("input_conflict") { _ = try prepare(true) }
  let first = try prepare(false)
  precondition(first.down.getIntegerValueField(.keyboardEventAutorepeat) == 0)
  var released = false
  driver.recordDown(target: target, route: "direct", key: try driver.canonicalKey("Enter"), receiver: a) { released = true }
  _ = try driver.releaseInputs(owner: driver.owner, input: ["key": "Return"])
  precondition(released && driver.held.isEmpty)
  driver.recordDown(target: target, route: "direct", key: "X", receiver: a) {}
  driver.recordDown(target: target, route: "direct", key: "shift", flags: .maskShift, receiver: a) {}
  reject("input_conflict") { _ = try prepare(false) }
  reject("input_conflict") { _ = try prepare(true, route: "system") }
  reject("input_conflict") {
    _ = try driver.prepareDown(MacKey.parse("shift"), repeating: true, source: source,
                               target: target, route: "direct")
  }
  let repeated = try prepare(true)
  precondition(repeated.down.getIntegerValueField(.keyboardEventAutorepeat) == 0)
  precondition(repeated.down.flags == .maskShift && driver.held.count == 2)
  try driver.checkKeyReceiver((a, nil), initial: (a, nil))
  reject("wrong_focus") { try driver.checkKeyReceiver((b, nil), initial: (b, nil)) }
  reject("wrong_focus") { try driver.checkKeyReceiver((a, nil), initial: (a, b)) }
  reject("wrong_focus") { try driver.checkKeyReceiver((a, b), initial: (a, a)) }
  _ = try driver.releaseInputs(owner: driver.owner)
  driver.recordDown(target: target, route: "system", key: "X", receiver: a) {}
  let systemRepeat = try prepare(true, route: "system")
  precondition(systemRepeat.down.getIntegerValueField(.keyboardEventAutorepeat) == 1)
  _ = try driver.releaseInputs(owner: driver.owner)
  reject("wrong_focus") { try driver.checkKeyReceiver((b, nil), initial: (a, nil)) }
}

@MainActor private func testPrivatePasteboard() async throws {
  let board = NSPasteboard.withUniqueName()
  defer { board.releaseGlobally() }
  board.prepareForNewContents(with: .currentHostOnly)
  func transaction() -> MacClipboard { MacClipboard(board, requestID: "request:aaaaaaaaaaaaaaaaaaaaaaaaaa") }
  let original = NSPasteboardItem(), second = NSPasteboardItem()
  let custom = NSPasteboard.PasteboardType("dev.pulsara.fixture")
  let bytes = Data([0, 42, 0, 255])
  precondition(original.setData(bytes, forType: custom))
  precondition(original.setString("原文", forType: .string))
  precondition(second.setString("other", forType: .string))
  precondition(board.writeObjects([original, second]))
  let html = "<b>春 🌕 &amp; café</b><br>next<script>hidden</script>"
  let content = try PasteContent(html, format: "html")
  let first = transaction()
  try await first.paste(content, monitor: {}, check: {}, dispatch: { owned in
    try owned()
    precondition(board.data(forType: .html) == Data(html.utf8))
    precondition(board.string(forType: .string) == "春 🌕 & café\nnext")
  }, confirmed: { true })
  precondition(first.outcome == "restored" && first.consumed == true)
  precondition(board.pasteboardItems?.count == 2)
  precondition(board.data(forType: custom) == bytes && board.string(forType: .string) == "原文\nother")
  precondition(board.pasteboardItems?.last?.string(forType: .string) == "other")

  let md = try PasteContent("**标题**\n- one", format: "md")
  let interrupted = transaction()
  do {
    try await interrupted.paste(md, monitor: {}, check: {}, dispatch: { owned in
      try owned()
      precondition(board.string(forType: .string) == md.text && board.data(forType: .html) == nil)
      throw NativeError.cancelled
    }, confirmed: { false })
    preconditionFailure("Cancelled paste completed")
  } catch let error as NativeError { precondition(error.code == "cancelled") }
  precondition(interrupted.outcome == "restored" && interrupted.consumed == nil)
  precondition(board.pasteboardItems?.count == 2 && board.data(forType: custom) == bytes)

  let external = transaction()
  do {
    try await external.paste(md, monitor: {}, check: {}, dispatch: { owned in
      board.clearContents()
      precondition(board.setString("user copy", forType: .string))
      try owned()
    }, confirmed: { false })
    preconditionFailure("New clipboard owner ignored")
  } catch let error as NativeError { precondition(error.code == "interference") }
  precondition(board.string(forType: .string) == "user copy" && external.outcome == "changedExternally")

  let beforeWrite = transaction()
  var validations = 0
  do {
    try await beforeWrite.paste(md, monitor: {}, check: {
      validations += 1
      if validations == 2 {
        board.clearContents()
        precondition(board.setString("copied during snapshot", forType: .string))
      }
    }, dispatch: { _ in preconditionFailure("Stale snapshot reached dispatch") }, confirmed: { false })
    preconditionFailure("Clipboard changed during preservation")
  } catch let error as NativeError { precondition(error.code == "interference") }
  precondition(board.string(forType: .string) == "copied during snapshot")
  precondition(beforeWrite.outcome == "changedExternally")

  // Spec §6.2 gives readers one second. Neither a read by an unknown process
  // nor a missed read proves what the targeted control consumed.
  let plain = try PasteContent("fixture", format: "text")
  try await testPasteWaitingForReader(board, plain)
  let unverified = transaction()
  try await unverified.paste(plain, monitor: {}, check: {}, dispatch: { owned in
    try owned()
    precondition(board.string(forType: .string) == "fixture")
  }, confirmed: { false })
  precondition(unverified.consumed == nil && unverified.outcome == "restored")
  board.clearContents()
  let delayed = transaction()
  var attempts = 0
  try await delayed.paste(plain, monitor: {}, check: {}, dispatch: { _ in attempts += 1 },
                          confirmed: { preconditionFailure("Confirmed without a reader") })
  precondition(delayed.outcome == "restored" && delayed.consumed == nil && attempts == 1)
  precondition(board.pasteboardItems?.isEmpty == true)

  // Cross the per-operation preservation budget without retaining any other
  // clipboard data. The helper must reject the paste before clearing.
  precondition(board.setData(Data(count: cellByteLimit + 1), forType: custom))
  let originalCount = board.changeCount
  let oversized = transaction()
  do {
    try await oversized.paste(plain, monitor: {}, check: {}, dispatch: { _ in
      preconditionFailure("Oversized clipboard reached dispatch")
    }, confirmed: { false })
    preconditionFailure("Oversized clipboard accepted")
  } catch let error as NativeError { precondition(error.code == "resource_exhausted") }
  precondition(board.changeCount == originalCount && oversized.outcome == "unchanged")
}

@MainActor private func testPasteWaitingForReader(_ board: NSPasteboard, _ content: PasteContent) async throws {
  func transaction() -> MacClipboard { MacClipboard(board, requestID: "request:aaaaaaaaaaaaaaaaaaaaaaaaaa") }
  let original = board.string(forType: .string)
  var attempts = 0
  var read = false
  var checked = false
  let deferred = transaction()
  try await deferred.paste(content, monitor: {}, check: {
    if attempts > 0 {
      // The receiver cannot respond to synchronous AX before its clipboard
      // request, queued on our own main thread, has returned.
      precondition(read)
      checked = true
    }
  }, dispatch: { owned in
    try owned()
    attempts += 1
    Task { @MainActor in read = board.string(forType: .string) == content.text }
  }, confirmed: { checked })
  precondition(attempts == 1 && checked && deferred.consumed == true)
  precondition(deferred.outcome == "restored" && board.string(forType: .string) == original)

  let moved = transaction()
  attempts = 0
  do {
    try await moved.paste(content, monitor: {}, check: {
      if attempts > 0 { throw NativeError("wrong_focus", "Focus changed") }
    }, dispatch: { owned in
      try owned()
      attempts += 1
      precondition(board.string(forType: .string) == content.text)
    }, confirmed: { preconditionFailure("Confirmed text in a different control") })
    preconditionFailure("Lost receiver ignored")
  } catch let error as NativeError { precondition(error.code == "wrong_focus") }
  precondition(attempts == 1 && moved.consumed == nil && moved.outcome == "restored")
  precondition(board.string(forType: .string) == original)

  let busy = transaction()
  attempts = 0
  try await busy.paste(content, monitor: {}, check: {
    if attempts > 0 { throw NativeError("incomplete", "Receiver is busy") }
  }, dispatch: { owned in
    try owned()
    attempts += 1
    precondition(board.string(forType: .string) == content.text)
  }, confirmed: { preconditionFailure("Unverified receiver") })
  precondition(attempts == 1 && busy.consumed == nil && busy.outcome == "restored")
  precondition(board.string(forType: .string) == original)

  // Losing ownership after dispatch ends the wait, including when a clipboard
  // reader has already requested bytes without a verifiable control change.
  for readBeforeCopy in [false, true] {
    let copied = transaction()
    attempts = 0
    try await copied.paste(content, monitor: {
      board.clearContents()
      precondition(board.setString("newer copy", forType: .string))
    }, check: {}, dispatch: { owned in
      try owned()
      attempts += 1
      if readBeforeCopy { precondition(board.string(forType: .string) == content.text) }
    }, confirmed: { preconditionFailure("Confirmed a paste after losing ownership") })
    precondition(attempts == 1 && copied.consumed == nil && copied.outcome == "changedExternally")
    precondition(board.string(forType: .string) == "newer copy")
  }

  let confirmed = transaction()
  attempts = 0
  try await confirmed.paste(content, monitor: {}, check: {}, dispatch: { owned in
    try owned()
    attempts += 1
    precondition(board.string(forType: .string) == content.text)
  }, confirmed: {
    board.clearContents()
    precondition(board.setString("after confirmation", forType: .string))
    return true
  })
  precondition(attempts == 1 && confirmed.consumed == true && confirmed.outcome == "changedExternally")
  precondition(board.string(forType: .string) == "after confirmation")

  let cancelled = transaction()
  attempts = 0
  do {
    try await cancelled.paste(content, monitor: {}, check: {}, dispatch: { owned in
      try owned()
      attempts += 1
      board.clearContents()
      precondition(board.setString("during cancellation", forType: .string))
      throw NativeError.cancelled
    }, confirmed: { false })
    preconditionFailure("Clipboard change masked cancellation")
  } catch let error as NativeError { precondition(error.code == "cancelled") }
  precondition(attempts == 1 && cancelled.consumed == nil && cancelled.outcome == "changedExternally")
  precondition(board.string(forType: .string) == "during cancellation")
}
