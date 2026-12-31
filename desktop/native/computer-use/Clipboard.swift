import AppKit
import ApplicationServices

// The pasteboard server can request any promised representation on any thread.
// This tells us that a reader asked for bytes, never which app consumed them.
private final class PasteProvider: NSObject, NSPasteboardItemDataProvider, @unchecked Sendable {
  private let lock = NSLock()
  private var values: [NSPasteboard.PasteboardType: Data]
  private var supplied: Bool?

  init(_ values: [NSPasteboard.PasteboardType: Data]) { self.values = values }

  func pasteboard(_ pasteboard: NSPasteboard?, item: NSPasteboardItem,
                  provideDataForType type: NSPasteboard.PasteboardType) {
    lock.withLock {
      guard let data = values[type] else { return }
      supplied = item.setData(data, forType: type) && supplied != false
    }
  }

  var read: Bool? { lock.withLock { supplied } }
  func close() { lock.withLock { values.removeAll() } }
}

struct PasteContent {
  let text: String
  let html: Data?

  init(_ input: String, format: String) throws {
    guard !input.isEmpty else { throw NativeError("invalid_argument", "paste requires nonempty text.") }
    switch format {
    case "text", "md":
      text = input
      html = nil
    case "html":
      // Parse locally, without rendering, fetching linked resources or running
      // script. Tidy needs a complete document for fragments and bare text.
      let wrapped = "<html><head><meta charset=\"utf-8\"></head><body>\(input)</body></html>"
      guard let document = try? XMLDocument(xmlString: wrapped,
        options: [.documentTidyHTML, .nodeLoadExternalEntitiesNever]),
        let body = document.rootElement()?.elements(forName: "body").first
      else { throw NativeError("invalid_argument", "Cannot prepare a text representation of this HTML.") }
      let excluded = try? body.nodes(forXPath: ".//script|.//style|.//template")
      excluded?.forEach { $0.detach() }
      for node in (try? body.nodes(forXPath: ".//br")) ?? [] { node.stringValue = "\n" }
      text = body.stringValue ?? ""
      html = Data(input.utf8)
    default:
      throw NativeError("invalid_argument", "Use text, html or md as the paste format.")
    }
  }
}

// Evidence is only possible for a readable, unprotected selection whose exact
// UTF-16 replacement changes the value. A data request alone isn't evidence.
struct PasteEvidence {
  let expected: String

  init?(value: String, selection: NSRange, insertion: String) {
    guard !insertion.isEmpty, SemanticSelection.valid(selection, in: value) else { return nil }
    let replacement = (value as NSString).replacingCharacters(in: selection, with: insertion)
    guard !replacement.utf16.elementsEqual(value.utf16) else { return nil }
    expected = replacement
  }

  init?(focus: AXUIElement?, insertion: String) {
    guard let focus, (try? axProtected(focus)) == false,
      let selection = SemanticValue.rangeValue(try? axAttribute(focus, kAXSelectedTextRangeAttribute)),
      let value = try? axAttribute(focus, kAXValueAttribute) as? String
    else { return nil }
    self.init(value: value, selection: selection, insertion: insertion)
  }

  func confirmed(_ focus: AXUIElement?) -> Bool {
    guard let focus, (try? axProtected(focus)) == false,
      let value = try? axAttribute(focus, kAXValueAttribute) as? String
    else { return false }
    return expected.utf16.elementsEqual(value.utf16)
  }
}

@MainActor final class MacClipboard {
  private static let marker = NSPasteboard.PasteboardType("dev.pulsara.paste-request")
  private let board: NSPasteboard
  private let request: Data
  private(set) var outcome = "unchanged"
  private(set) var consumed: Bool?

  init(_ board: NSPasteboard, requestID: String) {
    self.board = board
    request = Data(requestID.utf8)
  }

  // Materialize each type into a fresh item *before* clearing the original.
  // Never return or log any bytes, type names or representations from it.
  private func snapshot() throws -> [NSPasteboardItem] {
    if #available(macOS 15.4, *), board.accessBehavior == .alwaysDeny {
      throw NativeError("denied", "macOS denied clipboard access. Check Paste from Other Apps in System Settings.")
    }
    let unavailable = NativeError("unavailable", "Cannot safely preserve this clipboard. No paste was sent.")
    guard let items = board.pasteboardItems else { throw unavailable }
    var remaining = cellByteLimit
    return try items.map { item in
      let copy = NSPasteboardItem()
      let types = item.types
      guard !types.isEmpty else { throw unavailable }
      for type in types {
        try Task.checkCancellation()
        guard let data = item.data(forType: type) else { throw unavailable }
        guard data.count <= remaining else {
          throw NativeError("resource_exhausted", "Clipboard preservation exceeds the 32 MiB paste budget. Clipboard unchanged.")
        }
        remaining -= data.count
        guard copy.setData(data, forType: type) else { throw unavailable }
      }
      return copy
    }
  }

  private func ownsClipboard(_ count: Int, marker: Bool = true) -> Bool {
    guard board.changeCount == count,
      !marker || (board.data(forType: Self.marker) == request && board.changeCount == count)
    else {
      outcome = "changedExternally"
      return false
    }
    return true
  }

  private func checkOwnership(_ count: Int, marker: Bool = true) throws {
    guard ownsClipboard(count, marker: marker) else {
      throw NativeError("interference", "Paste interrupted before dispatch completed.",
                        meta: ["interference": ["unknown"]])
    }
  }

  // Cleanup owns only the clipboard outcome, never the dispatch result or its error.
  private func restore(_ saved: [NSPasteboardItem], count: Int, published: Bool) {
    guard outcome != "changedExternally", ownsClipboard(count, marker: published) else { return }
    outcome = "unknown"
    let cleared = board.prepareForNewContents(with: .currentHostOnly)
    guard ownsClipboard(cleared, marker: false) else { return }
    let restored = saved.isEmpty || board.writeObjects(saved)
    guard ownsClipboard(cleared, marker: false), restored else { return }
    outcome = "restored"
  }

  func paste(_ content: PasteContent, monitor: () throws -> Void, check: () throws -> Void,
             dispatch: (_ checkOwnership: () throws -> Void) async throws -> Void,
             confirmed: () -> Bool) async throws {
    var values: [NSPasteboard.PasteboardType: Data] = [.string: Data(content.text.utf8)]
    values[.html] = content.html
    let provider = PasteProvider(values)
    defer { provider.close() }
    let item = NSPasteboardItem()
    let types: [NSPasteboard.PasteboardType] = content.html == nil ? [.string] : [.html, .string]
    guard item.setDataProvider(provider, forTypes: types), item.setData(request, forType: Self.marker)
    else { throw NativeError("unavailable", "Cannot prepare the temporary clipboard. No paste was sent.") }
    try check()
    let original = board.changeCount
    let saved = try snapshot()
    try check()
    try checkOwnership(original, marker: false)
    let count = board.prepareForNewContents(with: .currentHostOnly)
    outcome = "unknown"
    try checkOwnership(count, marker: false)
    let published = board.writeObjects([item])
    defer { restore(saved, count: count, published: published) }
    guard published else { throw NativeError("native_error", "Clipboard write failed. No paste was sent.") }
    outcome = "replaced"
    try checkOwnership(count)
    try await dispatch { try self.checkOwnership(count) }

    // Once the whole gesture was sent, a new owner ends observation and
    // restoration. Neither clipboard ownership nor a read proves consumption.
    let clock = ContinuousClock()
    let deadline = clock.now.advanced(by: .seconds(1))
    while true {
      // The receiver may be waiting for a promised-data callback on this
      // thread. Avoid synchronous AX queries until a reader has the bytes.
      try monitor()
      let supplied = provider.read
      if supplied == false {
        throw NativeError("native_error", "A clipboard reader could not obtain the data.")
      }
      guard ownsClipboard(count) else { return }
      if supplied == true {
        do {
          try check()
        } catch let error as NativeError
          where ["incomplete", "unavailable", "native_error"].contains(error.code)
        {
          // A busy receiver may not answer AX after accepting the gesture.
          // Keep confirmed focus conflicts, revocation and cancellation fatal.
          return
        }
        if confirmed() {
          consumed = true
          return
        }
      }
      // A reader can be late. End the temporary write with consumption
      // unknown, just as when an unrelated reader requested the bytes.
      if clock.now >= deadline { return }
      try await clock.sleep(until: min(deadline, clock.now.advanced(by: .milliseconds(20))))
    }
  }
}
