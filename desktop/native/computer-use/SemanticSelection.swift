import ApplicationServices
import Foundation

struct SemanticSelection {
  let original: String
  let range: NSRange

  static func valid(_ range: NSRange, in value: String) -> Bool {
    let units = value.utf16
    guard range.location >= 0, range.length >= 0, range.location <= units.count,
      range.length <= units.count - range.location
    else { return false }
    let start = units.index(units.startIndex, offsetBy: range.location)
    let end = units.index(start, offsetBy: range.length)
    // A UTF-16 offset can be inside a surrogate pair, CRLF or a grapheme cluster.
    return start.samePosition(in: value) != nil && end.samePosition(in: value) != nil
  }

  init(original: String, text: String, options: JSON) throws {
    let mode = options["mode"] as? String ?? "text"
    guard !text.isEmpty, ["text", "before", "after"].contains(mode),
      options.allSatisfy({ ["mode", "prefix", "suffix"].contains($0.key) && $0.value is String })
    else {
      throw NativeError(
        "invalid_argument",
        "Use nonempty text, optional adjacent prefix/suffix and mode text, before or after.")
    }
    let prefix = options["prefix"] as? String ?? ""
    let suffix = options["suffix"] as? String ?? ""
    let needle = prefix + text + suffix
    let needleLength = needle.utf16.count
    let source = original as NSString
    let offset = prefix.utf16.count
    let length = text.utf16.count
    var search = NSRange(location: 0, length: source.length)
    var found: NSRange?
    while search.length >= needleLength {
      let hit = source.range(of: needle, options: .literal, range: search)
      if hit.location == NSNotFound { break }
      let candidate = NSRange(location: hit.location + offset, length: length)
      if Self.valid(candidate, in: original) {
        guard found == nil else {
          throw NativeError(
            "ambiguous",
            "Multiple matches. Supply adjacent prefix or suffix to select one occurrence.")
        }
        found = candidate
      }
      // Overlap matters, e.g. "aa" occurs twice in "aaa".
      search.location = hit.location + 1
      search.length = source.length - search.location
    }
    guard let match = found else {
      throw NativeError(
        "not_found", "No whole-character match with that exact context. Read the control again.")
    }
    self.original = original
    switch mode {
    case "before": range = NSRange(location: match.location, length: 0)
    case "after": range = NSRange(location: NSMaxRange(match), length: 0)
    default: range = match
    }
  }

  func checkValue(_ current: String?) throws {
    guard let current, current.utf16.elementsEqual(original.utf16) else {
      throw NativeError(
        "stale_observation",
        "The control text changed or is unreadable. Observe it again before selecting.")
    }
  }

  func checkReadback(_ actual: CFTypeRef?, value: String?) throws {
    try checkValue(value)
    guard SemanticValue.rangeValue(actual) == range else {
      throw NativeError(
        "interference",
        "The control did not retain both selection endpoints. Inspect the selection before input.")
    }
  }
}

struct VerifiedSelection {
  let targetIdentity: JSON
  let element: AXUIElement
  let selection: SemanticSelection
  var confirmed = false

  func checkReadback() throws {
    try selection.checkReadback(
      axAttribute(element, kAXSelectedTextRangeAttribute),
      value: axAttribute(element, kAXValueAttribute) as? String)
  }
}

extension Driver {
  func invalidateSelectedText() { selectedText = nil }

  func verifySelectedText(_ currentFocus: AXUIElement?, target: NativeTarget) throws {
    guard let previous = selectedText else { return }
    // The caller has independently authorized this target. A selection made
    // in another window cannot be a precondition for input to the new one.
    guard NSDictionary(dictionary: previous.targetIdentity).isEqual(to: target.identity) else {
      invalidateSelectedText()
      return
    }
    guard previous.confirmed, let currentFocus, CFEqual(previous.element, currentFocus) else {
      throw NativeError(
        "wrong_focus",
        "Cannot confirm the selected control has focus. Check the target and select text again.")
    }
    try checkElement(previous.element, in: target)
    try previous.checkReadback()
  }
}
