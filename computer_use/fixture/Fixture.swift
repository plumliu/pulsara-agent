import AppKit

// Public observations use the top-left of the window frame, in points.
@MainActor private func localPoint(_ point: NSPoint, in window: NSWindow) -> [CGFloat] {
  [point.x, window.frame.height - point.y]
}

// Deliberately has no accessibility element, action, or child buttons.
@MainActor private final class Pad: NSView {
  let dot = NSBezierPath(ovalIn: NSRect(x: 24, y: 29, width: 52, height: 52))
  let goal = NSRect(x: 202, y: 21, width: 86, height: 68)
  var firstMouseChecks = 0
  var hits = 0
  var drops = 0
  var tracking = false
  var dragged = false
  let countLabel = NSTextField(labelWithString: "Hits 0     Drops 0")

  override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
    firstMouseChecks += 1
    return !CommandLine.arguments.contains("--reject-first-mouse")
  }

  override func draw(_ dirtyRect: NSRect) {
    NSColor.controlBackgroundColor.setFill()
    NSBezierPath(roundedRect: bounds, xRadius: 12, yRadius: 12).fill()
    let purple = NSColor(srgbRed: 163 / 255, green: 31 / 255, blue: 239 / 255, alpha: 1)
    (hits == 0 ? purple : NSColor.systemGreen).setFill()
    dot.fill()
    NSColor.systemBlue.setStroke()
    let box = NSBezierPath(roundedRect: goal, xRadius: 10, yRadius: 10)
    box.lineWidth = 4
    box.stroke()
  }

  override func mouseDown(with event: NSEvent) {
    tracking = dot.contains(convert(event.locationInWindow, from: nil))
    dragged = false
  }

  override func mouseDragged(with event: NSEvent) {
    dragged = true
  }

  override func mouseUp(with event: NSEvent) {
    guard tracking else { return }
    tracking = false
    let end = convert(event.locationInWindow, from: nil)
    if dragged && goal.contains(end) { drops += 1 }
    if !dragged && dot.contains(end) { hits += 1 }
    countLabel.stringValue = "Hits \(hits)     Drops \(drops)"
    needsDisplay = true
  }
}

@MainActor private final class Grid: NSView {
  override var isFlipped: Bool { true }

  override func draw(_ dirtyRect: NSRect) {
    for row in 0..<20 {
      for column in 0..<8 {
        let tile = NSRect(x: column * 76, y: row * 30, width: 76, height: 30)
        if !dirtyRect.intersects(tile) { continue }
        NSColor.alternatingContentBackgroundColors[(column + row) % 2].setFill()
        tile.fill()
        ("R\(row) C\(column)" as NSString).draw(
          at: NSPoint(x: tile.minX + 9, y: tile.minY + 7),
          withAttributes: [.foregroundColor: NSColor.labelColor])
      }
    }
  }
}

@MainActor private final class Card: NSObject {
  let window = NSWindow(
    contentRect: NSRect(x: 0, y: 0, width: 640, height: 410),
    styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
  let name: String
  let entry = NSTextField(string: "")
  let notes = NSTextView()
  static let samplePIN = "FixtureOnly42"
  var testPIN: NSSecureTextField?
  let result = NSTextField(labelWithString: "Not applied")
  let category = NSPopUpButton()
  let priority = NSSlider(value: 3, minValue: 0, maxValue: 10, target: nil, action: nil)
  let pinned = NSButton(checkboxWithTitle: "Pinned", target: nil, action: nil)
  let pad = Pad()
  let grid = NSScrollView()
  var applies = 0

  init(_ name: String, _ title: String) {
    self.name = name
    super.init()
    window.title = title
    window.isReleasedWhenClosed = false
    window.isRestorable = false
    window.tabbingMode = .disallowed
    window.acceptsMouseMovedEvents = true
    window.contentMinSize = window.contentView!.bounds.size
    window.setAccessibilityIdentifier("card-\(name)")

    func add(
      _ view: NSView, _ id: String, _ label: String?, _ x: Int, _ y: Int, _ width: Int,
      _ height: Int
    ) {
      view.frame = NSRect(x: x, y: y, width: width, height: height)
      view.setAccessibilityIdentifier(id)
      if let label { view.setAccessibilityLabel(label) }
      window.contentView!.addSubview(view)
    }
    let header = NSTextField(labelWithString: "Card \(name)")
    header.font = .systemFont(ofSize: 22, weight: .semibold)
    add(header, "card", nil, 20, 363, 140, 31)
    add(pinned, "pinned", nil, 181, 365, 95, 28)
    add(NSTextField(labelWithString: "Priority"), "priority-label", nil, 300, 367, 55, 22)
    add(priority, "priority", "Priority", 355, 365, 110, 28)
    let inspect = NSButton(title: "Details", target: self, action: #selector(showSheet))
    add(inspect, "details", nil, 505, 359, 118, 36)

    add(NSTextField(labelWithString: "Title"), "title-label", nil, 20, 322, 52, 22)
    entry.placeholderString = "Enter a title"
    entry.font = .systemFont(ofSize: 16)
    add(entry, "entry", "Title", 82, 319, 380, 28)
    category.addItems(withTitles: ["Draft", "Review", "Final"])
    add(category, "category", "Category", 477, 315, 146, 34)

    add(NSTextField(labelWithString: "Notes"), "notes-label", nil, 20, 278, 52, 22)
    let editor = NSScrollView()
    editor.hasVerticalScroller = true
    editor.borderType = .bezelBorder
    add(editor, "editor", nil, 82, 225, 538, 77)
    notes.frame.size = editor.contentSize
    notes.isRichText = false
    notes.isAutomaticQuoteSubstitutionEnabled = false
    notes.isAutomaticDashSubstitutionEnabled = false
    notes.isAutomaticTextReplacementEnabled = false
    notes.isAutomaticSpellingCorrectionEnabled = false
    notes.autoresizingMask = [.width]
    notes.textContainer?.widthTracksTextView = true
    notes.textContainerInset = NSSize(width: 4, height: 5)
    notes.string = "晨会🌙，晨会☀️"
    notes.font = .systemFont(ofSize: 16)
    notes.setAccessibilityIdentifier("notes")
    notes.setAccessibilityLabel("Notes")
    editor.documentView = notes

    let apply = NSButton(title: "Apply", target: self, action: #selector(applyTitle))
    add(apply, "apply", nil, 16, 176, 108, 36)
    result.font = .systemFont(ofSize: 15, weight: .medium)
    add(result, "result", "Result", 134, 181, 370, 26)
    let disabled = NSButton(title: "Publish", target: nil, action: nil)
    disabled.isEnabled = false
    add(disabled, "publish", nil, 505, 176, 118, 36)
    add(pad.countLabel, "counts", nil, 20, 135, 310, 22)
    add(pad, "pad", nil, 20, 18, 314, 110)
    pad.setAccessibilityElement(false)
    add(NSTextField(labelWithString: "Grid"), "grid-label", nil, 355, 135, 52, 22)
    if CommandLine.arguments.contains("--secure") {
      let field = NSSecureTextField()
      field.stringValue = Self.samplePIN
      add(NSTextField(labelWithString: "Test PIN"), "pin-label", nil, 414, 135, 64, 22)
      add(field, "test-pin", "Test PIN", 478, 135, 142, 26)
      testPIN = field
    }
    grid.hasHorizontalScroller = true
    grid.hasVerticalScroller = true
    grid.borderType = .bezelBorder
    grid.documentView = Grid(frame: NSRect(x: 0, y: 0, width: 608, height: 600))
    add(grid, "grid", "Grid", 355, 18, 265, 110)
    window.initialFirstResponder = entry
    let screen = NSScreen.main!.visibleFrame
    let x = name == "A" ? screen.minX + 24 : screen.maxX - window.frame.width - 24
    window.setFrameTopLeftPoint(NSPoint(x: x, y: screen.maxY - 32))
    if CommandLine.arguments.contains("--visible") {
      window.orderFrontRegardless()
    } else {
      window.orderBack(nil)
    }
    window.displayIfNeeded()
  }

  @objc func applyTitle() {
    applies += 1
    let message = "Applied \(applies) · \(entry.stringValue)"
    result.stringValue = "Applying…"
    // A visibly asynchronous result for waitFor. Count every press, even duplicates.
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { self.result.stringValue = message }
  }

  @objc func showSheet() {
    guard window.attachedSheet == nil else { return }
    let panel = NSPanel(
      contentRect: NSRect(x: 0, y: 0, width: 310, height: 104), styleMask: [.titled],
      backing: .buffered, defer: false)
    panel.title = "Details"
    let label = NSTextField(labelWithString: "Card \(name) · \(category.titleOfSelectedItem ?? "")")
    label.frame = NSRect(x: 22, y: 59, width: 266, height: 24)
    panel.contentView!.addSubview(label)
    let done = NSButton(title: "Done", target: self, action: #selector(dismiss))
    done.frame = NSRect(x: 185, y: 10, width: 105, height: 36)
    panel.contentView!.addSubview(done)
    window.beginSheet(panel)
  }

  @objc func dismiss() {
    if let sheet = window.attachedSheet { window.endSheet(sheet) }
  }

  func snapshot() -> [String: Any] {
    func center(_ view: NSView, _ rect: NSRect) -> [CGFloat] {
      let point = view.convert(NSPoint(x: rect.midX, y: rect.midY), to: nil)
      return localPoint(point, in: window)
    }
    func selection(_ field: NSTextView) -> [String: Any] {
      let range = field.selectedRange()
      return [
        "location": range.location, "length": range.length,
        "text": (field.string as NSString).substring(with: range),
      ]
    }
    let edit = entry.currentEditor() as? NSTextView
    let focus =
      edit != nil ? "entry" : (window.firstResponder as? NSView)?.accessibilityIdentifier()
    let scroll = grid.contentView.bounds.origin
    var snapshot: [String: Any] = [
      "window": window.windowNumber, "title": window.title, "card": name,
      "occluded": !window.occlusionState.contains(.visible),
      "titleField": center(entry, entry.bounds),
      "origin": [window.frame.minX, NSScreen.screens[0].frame.maxY - window.frame.maxY],
      "size": [window.frame.width, window.frame.height], "key": window.isKeyWindow,
      "minimized": window.isMiniaturized, "sheet": window.attachedSheet?.windowNumber as Any,
      "focus": focus as Any, "entry": edit?.string ?? entry.stringValue,
      "entry_selection": edit.map(selection) as Any,
      "notes": notes.string, "selection": selection(notes),
      "pinned": pinned.state == .on, "priority": priority.doubleValue,
      "choice": category.titleOfSelectedItem as Any, "applies": applies,
      "result": result.stringValue,
      "dot": center(pad, pad.dot.bounds), "drop": center(pad, pad.goal),
      "painted_hits": pad.hits, "drops": pad.drops, "first_mouse_checks": pad.firstMouseChecks,
      "scroller": center(grid, grid.bounds), "scroll": [scroll.x, scroll.y],
    ]
    if let testPIN {
      let editor = testPIN.currentEditor()
      if editor != nil { snapshot["focus"] = "test-pin" }
      snapshot["pinCenter"] = center(testPIN, testPIN.bounds)
      snapshot["secure_changed"] = (editor?.string ?? testPIN.stringValue) != Self.samplePIN
    }
    return snapshot
  }
}

// The test's private pipe can perturb the window inventory and geometry.
// It has no operation to edit controls, perform gestures, or set outcomes.
@MainActor private final class Fixture: NSObject, NSApplicationDelegate, NSWindowDelegate {
  var cards = [Card]()
  var events = [[String: Any]]()
  var wasActive = false
  let pipe = CommandLine.arguments.contains("--pipe")
  private let restorePointer = CommandLine.arguments.contains("--system-probe")
    ? CGEvent(source: nil)?.location : nil
  private let movement = CGEventSource.counterForEventType(.hidSystemState, eventType: .mouseMoved)

  func applicationWillTerminate(_ notification: Notification) {
    // Only undo this test's motion while the pointer is still on our test dot.
    guard let restorePointer, let card = cards.first,
      movement == CGEventSource.counterForEventType(.hidSystemState, eventType: .mouseMoved)
    else { return }
    let local = card.window.convertPoint(fromScreen: NSEvent.mouseLocation)
    if card.pad.dot.contains(card.pad.convert(local, from: nil)) {
      CGWarpMouseCursorPosition(restorePointer)
    }
  }

  func applicationDidBecomeActive(_ notification: Notification) { wasActive = true }
  func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { !pipe }

  func windowWillClose(_ notification: Notification) {
    cards.removeAll { $0.window === notification.object as? NSWindow }
  }

  func applicationDidFinishLaunching(_ notification: Notification) {
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(
      withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    let main = NSMenu()
    main.addItem(NSMenuItem())
    main.addItem(withTitle: "Edit", action: nil, keyEquivalent: "").submenu = edit
    NSApp.mainMenu = main

    cards.append(Card("A", "Draft"))
    let args = CommandLine.arguments
    let mode = args.firstIndex(of: "--windows").flatMap { args.dropFirst($0 + 1).first }
    if mode == "same" || mode == "different" {
      cards.append(Card("B", mode == "same" ? "Draft" : "Archive"))
    }
    for card in cards { card.window.delegate = self }
    if CommandLine.arguments.contains("--sheet") { cards[0].showSheet() }
    guard pipe else { return }
    NSEvent.addLocalMonitorForEvents(matching: .any) { [weak self] event in
      self?.record(event)
      return event
    }
    reply()
    DispatchQueue.global().async {
      while let line = readLine() {
        DispatchQueue.main.async { self.receive(line) }
      }
      DispatchQueue.main.async { NSApp.terminate(nil) }
    }
  }

  func record(_ event: NSEvent) {
    guard let type = Self.eventNames[event.type] else { return }
    var row: [String: Any] = [
      "timestamp": event.timestamp, "flags": event.modifierFlags.rawValue,
      "window": event.windowNumber, "type": type,
    ]
    switch event.type {
    case .keyDown, .keyUp, .flagsChanged:
      if cards.contains(where: { $0.testPIN?.currentEditor() != nil }) { break }
      row["keyCode"] = event.keyCode
      if event.type != .flagsChanged {
        row["characters"] = event.characters
        row["repeat"] = event.isARepeat
      }
    default:
      if let window = event.window {
        row["location"] = localPoint(event.locationInWindow, in: window)
      }
      switch event.type {
      case .scrollWheel:
        row["delta"] = [event.scrollingDeltaX, event.scrollingDeltaY]
      case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
        row["delta"] = [event.deltaX, event.deltaY]
        if event.type != .mouseMoved { row["button"] = event.buttonNumber }
      default:
        row["button"] = event.buttonNumber
        row["clicks"] = event.clickCount
      }
    }
    events.append(row)
  }

  // NSEvent.EventType describes itself as a raw integer, not the SDK name.
  static let eventNames: [NSEvent.EventType: String] = [
    .keyDown: "keyDown", .keyUp: "keyUp", .flagsChanged: "flagsChanged",
    .mouseMoved: "mouseMoved", .scrollWheel: "scrollWheel",
    .leftMouseDown: "leftMouseDown", .leftMouseUp: "leftMouseUp",
    .leftMouseDragged: "leftMouseDragged",
    .rightMouseDown: "rightMouseDown", .rightMouseUp: "rightMouseUp",
    .rightMouseDragged: "rightMouseDragged",
    .otherMouseDown: "otherMouseDown", .otherMouseUp: "otherMouseUp",
    .otherMouseDragged: "otherMouseDragged",
  ]

  func receive(_ line: String) {
    guard let request = try? JSONDecoder().decode([String: String].self, from: Data(line.utf8)),
      let op = request["op"]
    else { return reply(error: "Invalid request") }
    if op == "state" { return reply() }
    guard let card = cards.first(where: { $0.name == (request["card"] ?? "A") }) else {
      return reply(error: "Unknown card")
    }
    let window = card.window
    switch op {
    case "minimize": window.miniaturize(nil)
    case "quitPeers":
      for peer in peers() { peer.terminate() }
    case "cover", "stack":
      card.pad.isHidden = true
      card.entry.setAccessibilityLabel("Cover title")
      let frame = cards[0].window.frame
      window.setFrame(op == "stack" ? frame : frame.insetBy(dx: -14, dy: -14), display: true)
      if card === cards[0] {
        window.orderFrontRegardless()
      } else {
        window.order(.above, relativeTo: cards[0].window.windowNumber)
      }
    case "move":
      window.setFrameOrigin(NSPoint(x: window.frame.minX + 25, y: window.frame.minY - 25))
    case "resize":
      window.setContentSize(
        NSSize(width: window.frame.width + 40, height: window.contentView!.frame.height))
    case "sheet": card.showSheet()
    case "dismiss": card.dismiss()
    case "close", "replace":
      card.dismiss()
      window.close()
      if op == "replace" {
        let replacement = Card(card.name, window.title)
        replacement.window.delegate = self
        cards.append(replacement)
      }
    default: return reply(error: "Unknown operation")
    }
    reply()
  }

  // A launch test can create another copy without the test pipe. Only the
  // executable in this exact temporary bundle belongs to this fixture.
  private func peers() -> [NSRunningApplication] {
    guard let executable = Bundle.main.executableURL?.resolvingSymlinksInPath() else { return [] }
    return NSRunningApplication.runningApplications(withBundleIdentifier: "dev.pulsara.fixture").filter {
      $0.processIdentifier != getpid() && !$0.isTerminated && $0.executableURL?.resolvingSymlinksInPath() == executable
    }
  }

  func reply(error: String? = nil) {
    var value: [String: Any] = [
      "pid": ProcessInfo.processInfo.processIdentifier,
      "name": NSRunningApplication.current.localizedName as Any,
      "active": NSApp.isActive, "was_active": wasActive,
      "windows": cards.map { $0.snapshot() }, "events": events,
    ]
    if cards.count == 2,
      let order = NSWindow.windowNumbers(options: [])?.map(\.intValue),
      let a = order.firstIndex(of: cards[0].window.windowNumber),
      let b = order.firstIndex(of: cards[1].window.windowNumber)
    {
      value["coversA"] = b < a && cards[1].window.frame.contains(cards[0].window.frame)
    }
    if CommandLine.arguments.contains("--lifecycle") {
      value["peer_pids"] = peers().map(\.processIdentifier)
    }
    value["error"] = error
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: value) + Data([10]))
  }
}

@main private struct Launch {
  @MainActor static func main() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let delegate = Fixture()
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
  }
}
