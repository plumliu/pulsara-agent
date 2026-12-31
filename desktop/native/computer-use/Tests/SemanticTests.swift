import AppKit
import ApplicationServices
import Foundation

@MainActor func testSemanticParameters() throws {
  let desired = "new" as CFString
  precondition(valueMatches(desired) { desired } == true)
  precondition(valueMatches(desired) { "old" as CFString } == false)
  precondition(valueMatches(desired) { nil } == nil)
  precondition(valueMatches(kCFBooleanTrue) { NSNumber(value: 1) } == false)
  func expectError(_ code: String, _ operation: () throws -> Void) {
    do {
      try operation()
      preconditionFailure("Expected \(code)")
    } catch let error as NativeError {
      precondition(error.code == code, "Unexpected \(error.code), expected \(code)")
    } catch { preconditionFailure("\(error)") }
  }
  func argumentSchema(_ action: SemanticAction) -> JSON {
    let schema = action.parameters
    precondition(JSONSerialization.isValidJSONObject(schema))
    precondition(schema["additionalProperties"] as? Bool == false)
    precondition(schema["required"] as? [String] == (action.attribute == nil ? [] : ["argument"]))
    return (schema["properties"] as! JSON)["argument"] as! JSON
  }

  let primary = try SemanticAction.defaultName(in: ["AXPick", "AXPress"])
  let alternate = try SemanticAction.defaultName(in: ["AXCancel", "AXPick"])
  precondition(primary == "AXPress" && alternate == "AXPick")
  var dispatch = WindowEffect(nil)
  var submitted = [String]()
  expectError("native_error") {
    try dispatch.accessibility(primary, scope: "app") {
      submitted.append(primary)
      return .cannotComplete
    }
  }
  precondition(submitted == ["AXPress"] && dispatch.dispatch == "unknown")
  expectError("not_actionable") { _ = try SemanticAction.defaultName(in: ["AXShowMenu"]) }
  expectError("invalid_argument") { _ = try SemanticAction("") }
  let press = try SemanticAction("AXPress")
  precondition(argumentSchema(press)["type"] as? String == "null")
  let driver = Driver()
  let reply = try driver.semantic("actionSchema", ["AXPress"], target: nil)
  precondition((reply["parameters"] as? NSDictionary)?.isEqual(to: press.parameters) == true)
  // This is the test process itself, with no installed observations. Invalid
  // perform calls must fail on the schema before resolving an element.
  let target = NativeTarget(
    app: .current, appAX: AXUIElementCreateApplication(getpid()),
    window: nil, windowID: nil, bounds: nil, identity: [:], displays: [])
  let malformed: [[Any]] = [
    [JSON()], [JSON(), ""], [JSON(), "AXPress", false],
    [JSON(), "AXTextArea.AXValue.Set"], [JSON(), "AXButton.AXFocused.Set", 1],
  ]
  for args in malformed {
    do {
      _ = try driver.semantic("perform", args, target: target)
      preconditionFailure("An invalid perform operation was accepted.")
    } catch let error as NativeError {
      precondition(error.code == "invalid_argument")
      precondition((error.meta["effect"] as? JSON)?["dispatch"] as? String == "none")
    }
  }
  _ = try press.encode(nil)
  _ = try press.encode(NSNull())
  expectError("invalid_argument") { _ = try press.encode([:] as JSON) }
  expectError("unsupported") { _ = try SemanticAction("AXTable.AXSelectedCells.Set") }
  for field in ["AXChildrenInNavigationOrder", "AXFrame", "AXMakeScreenRectVisible"] {
    expectError("unsupported") { _ = try SemanticAction("AXWindow.\(field).Set") }
  }
  for field in ["AXDescription", "AXActivationPoint"] {
    let metadata = try SemanticAction("AXWindow.\(field).Set")
    let absent = try metadata.writable(status: .failure, flag: false)
    let advertised = try metadata.writable(status: .success, flag: true)
    precondition(!absent && advertised)
    expectError("incomplete") { _ = try metadata.writable(status: .cannotComplete, flag: false) }
  }
  let unknown = try SemanticAction("AXGroup.AXCustom.Set")
  expectError("incomplete") { _ = try unknown.writable(status: .failure, flag: false) }

  for key in [
    "AXFocused", "AXMain", "AXMinimized", "AXExpanded", "AXDisclosing", "AXSelected",
    "AXElementBusy", "AXEnabled", "AXFrontmost", "AXHidden",
  ] {
    let action = try SemanticAction("AXGroup.\(key).Set")
    precondition(argumentSchema(action)["type"] as? String == "boolean")
    let value = try action.encode(true)!
    precondition(CFGetTypeID(value) == CFBooleanGetTypeID())
    expectError("invalid_argument") { _ = try action.encode(1) }
    if key == "AXFocused" {
      precondition(argumentSchema(action)["const"] as? Bool == true)
      expectError("invalid_argument") { _ = try action.encode(false) }
    } else {
      _ = try action.encode(false)
    }
  }
  for key in ["AXOrientation", "AXSortDirection"] {
    let action = try SemanticAction("AXColumn.\(key).Set")
    let cases = argumentSchema(action)["enum"] as! [String]
    precondition(cases.count == 3)
    for item in cases { _ = try action.encode(item) }
    expectError("invalid_argument") { _ = try action.encode(cases[0].lowercased()) }
  }
  let field = try SemanticAction("AXTextField.AXValue.Set")
  expectError("invalid_argument") { _ = try field.encode(NSNull()) }
  expectError("invalid_argument") { _ = try field.encode(3.2) }
  let exact = " e\u{301}\n👐\t"
  let original = try field.encode(exact) as! String
  precondition(exact.utf16.elementsEqual(original.utf16))
  let adjustable = try SemanticAction("AXSlider.AXValue.Set")
  let values: [String: AnyObject] = [
    "AXValue": NSNumber(value: 4), "AXMinValue": NSNumber(value: 2),
    "AXMaxValue": NSNumber(value: 8), "AXAllowedValues": [1, 3, 4, 8, 10] as NSArray,
  ]
  try adjustable.validateWrite(adjustable.encode(8)!) { values[$0] }
  for invalid in [1, 5, 10] {
    expectError("out_of_bounds") {
      try adjustable.validateWrite(adjustable.encode(invalid)!) { values[$0] }
    }
  }
  expectError("invalid_argument") {
    try adjustable.validateWrite(adjustable.encode("4")!) { values[$0] }
  }
  expectError("invalid_argument") { _ = try adjustable.encode(Double.infinity) }
  expectError("invalid_argument") { _ = try adjustable.encode(false) }

  let custom = try SemanticAction("AXGroup.AXOffset.Set")
  let point = try custom.encode(["x": -12.5, "y": 0.0])!
  precondition(custom.liveType(point) == .point)
  precondition(custom.liveType(nil) == nil)
  precondition(custom.liveType(URL(fileURLWithPath: "/") as NSURL) == nil)
  expectError("invalid_argument") { _ = try custom.encode(["x": false, "y": true]) }
  expectError("invalid_argument") { _ = try custom.encode(["width": -1, "height": 2]) }
  expectError("invalid_argument") { _ = try custom.encode(["width": 2, "height": 2, "extra": 1]) }
  let size = try SemanticAction("AXWindow.AXSize.Set").encode(["width": 400, "height": 300])!
  precondition(custom.liveType(size) == .size)
  let move = try SemanticAction("AXWindow.AXPosition.Set")
  let screen = CGRect(x: -1200, y: 0, width: 1200, height: 800)
  let window = CGRect(x: 0, y: 0, width: 400, height: 300)
  try move.validateWindow(point, current: window, displays: [screen])
  expectError("out_of_bounds") {
    try move.validateWindow(
      move.encode(["x": 100, "y": 200])!, current: window, displays: [screen])
  }

  let multi = try SemanticAction("AXTextArea.AXSelectedTextRanges.Set")
  let first = ["location": 0, "length": 1]
  let second = ["location": 3, "length": 2]
  let ranges = try multi.encode([first, second])!
  precondition(SemanticValue.nativeType(ranges) == .ranges)
  try multi.validateWrite(ranges) { $0 == "AXValue" ? "x  😀" as CFString : ranges }
  expectError("out_of_bounds") {
    try multi.validateWrite(ranges) { $0 == "AXValue" ? "x 😀!" as CFString : ranges }
  }
  expectError("invalid_argument") { _ = try multi.encode([]) }
  expectError("invalid_argument") { _ = try multi.encode([first, first]) }
  expectError("invalid_argument") { _ = try multi.encode([second, first]) }
  expectError("invalid_argument") { _ = try multi.encode([first, ["location": 1, "length": 1]]) }
  expectError("invalid_argument") { _ = try multi.encode([first, ["location": 2, "length": 0]]) }
  expectError("invalid_argument") { _ = try multi.encode([["location": 1.5, "length": 0]]) }

  let phrase = "👩‍🚀e\u{301}\r\n"
  let source = "前\(phrase)中\(phrase)后"
  expectError("ambiguous") {
    _ = try SemanticSelection(original: source, text: phrase, options: [:])
  }
  expectError("ambiguous") { _ = try SemanticSelection(original: "aaa", text: "aa", options: [:]) }
  for invalid in ["👩", "\n", "\r", "e", "é"] {
    expectError("not_found") {
      _ = try SemanticSelection(original: phrase, text: invalid, options: [:])
    }
  }
  let start = 2 + phrase.utf16.count
  for mode in ["text", "before", "after"] {
    let selection = try SemanticSelection(
      original: source, text: phrase, options: ["prefix": "中", "suffix": "后", "mode": mode])
    let location = mode == "after" ? start + phrase.utf16.count : start
    let length = mode == "text" ? phrase.utf16.count : 0
    precondition(selection.range == NSRange(location: location, length: length))
    let encoded = try SemanticValue.encodedRange(selection.range)
    try selection.checkReadback(encoded, value: source)
    expectError("stale_observation") {
      try selection.checkReadback(encoded, value: source.precomposedStringWithCanonicalMapping)
    }
    var effect = WindowEffect(nil)
    try effect.accessibility("AXTextArea.AXSelectedTextRange.Set") { .success }
    expectError("interference") { try selection.checkReadback(nil, value: source) }
    precondition(effect.dispatch == "sent" && effect.deliveredTo == "window")
    driver.selectedText = VerifiedSelection(
      targetIdentity: target.identity, element: target.appAX, selection: selection)
    expectError("wrong_focus") { try driver.verifySelectedText(target.appAX, target: target) }
    driver.selectedText?.confirmed = true
    expectError("wrong_focus") { try driver.verifySelectedText(nil, target: target) }
    driver.invalidateSelectedText()
    try driver.verifySelectedText(nil, target: target)
    for changed in [
      NSRange(location: location + 1, length: length),
      NSRange(location: location, length: length + 1),
    ] {
      expectError("interference") {
        try selection.checkReadback(SemanticValue.encodedRange(changed), value: source)
      }
    }
  }
}
