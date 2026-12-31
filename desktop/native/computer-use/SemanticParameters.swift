import ApplicationServices
import Foundation

// AX owns the attribute types and their wire representation. Only these JSON shapes
// can cross the helper boundary. No AX element or text marker is ever an argument.
enum SemanticValue {
  case text, flag, number, point, size, range, ranges

  var schema: JSON {
    func pair(_ keys: [String], field: JSON) -> JSON {
      [
        "type": "object", "required": keys, "additionalProperties": false,
        "properties": Dictionary(uniqueKeysWithValues: keys.map { ($0, field) }),
      ]
    }
    switch self {
    case .text: return ["type": "string"]
    case .flag: return ["type": "boolean"]
    case .number: return ["type": "number"]
    case .point: return pair(["x", "y"], field: ["type": "number"])
    case .size: return pair(["width", "height"], field: ["type": "number", "minimum": 0])
    case .range:
      return pair(["location", "length"], field: ["type": "integer", "minimum": 0])
    case .ranges:
      return [
        "type": "array", "items": SemanticValue.range.schema, "minItems": 1,
        "description":
          "Use UTF-16 offsets. Multiple ranges must be nonempty, ordered and separated.",
      ]
    }
  }

  static func nativeType(_ raw: CFTypeRef) -> Self? {
    switch CFGetTypeID(raw) {
    case CFBooleanGetTypeID(): return .flag
    case CFStringGetTypeID(): return .text
    case CFNumberGetTypeID(): return .number
    case AXValueGetTypeID():
      switch AXValueGetType(raw as! AXValue) {
      case .cgPoint: return .point
      case .cgSize: return .size
      case .cfRange: return .range
      default: return nil
      }
    case CFArrayGetTypeID():
      if let values = raw as? [AnyObject], values.allSatisfy({ rangeValue($0) != nil }) {
        return .ranges
      }
      return nil
    default: return nil
    }
  }

  static func finite(_ raw: Any?) -> Double? {
    // NSNumber bridges 0/1 to Bool, so use the Core Foundation type tag.
    guard let n = raw as? NSNumber, CFGetTypeID(n) == CFNumberGetTypeID(),
      n.doubleValue.isFinite
    else { return nil }
    return n.doubleValue
  }

  static func rangeValue(_ raw: CFTypeRef?) -> NSRange? {
    var range = CFRange()
    guard let raw, CFGetTypeID(raw) == AXValueGetTypeID(),
      AXValueGetValue(raw as! AXValue, .cfRange, &range),
      range.location >= 0, range.length >= 0, range.location <= Int.max - range.length
    else { return nil }
    return NSRange(location: range.location, length: range.length)
  }

  static func encodedRange(_ range: NSRange) throws -> AXValue {
    var cf = CFRange(location: range.location, length: range.length)
    guard let result = AXValueCreate(.cfRange, &cf) else {
      throw NativeError("unavailable", "macOS could not encode the UTF-16 range.")
    }
    return result
  }

  private static func parseRange(_ value: JSON) throws -> NSRange {
    guard value.count == 2, let start = finite(value["location"]),
      let count = finite(value["length"]),
      let location = Int(exactly: start), let length = Int(exactly: count),
      location >= 0, length >= 0, location <= Int.max - length
    else {
      throw NativeError(
        "invalid_argument", "Expected nonnegative integer location and length in UTF-16 units.")
    }
    return NSRange(location: location, length: length)
  }

  static func encode(_ argument: Any) throws -> CFTypeRef {
    if let string = argument as? String { return string as CFString }
    if let number = argument as? NSNumber,
      CFGetTypeID(number) == CFBooleanGetTypeID() || finite(number) != nil
    {
      return number
    }
    if let pair = argument as? JSON, pair.count == 2 {
      if let x = finite(pair["x"]), let y = finite(pair["y"]) {
        var point = CGPoint(x: x, y: y)
        if let value = AXValueCreate(.cgPoint, &point) { return value }
      } else if let w = finite(pair["width"]), let h = finite(pair["height"]), w >= 0, h >= 0 {
        var size = CGSize(width: w, height: h)
        if let value = AXValueCreate(.cgSize, &size) { return value }
      } else if pair["location"] != nil {
        return try encodedRange(parseRange(pair))
      }
    } else if let list = argument as? [JSON], !list.isEmpty {
      var result = [AXValue]()
      var end: Int?
      for fields in list {
        let range = try parseRange(fields)
        guard list.count == 1 || range.length > 0, end.map({ $0 < range.location }) ?? true else {
          throw NativeError(
            "invalid_argument",
            "Multiple selections need ordered, nonempty UTF-16 ranges with gaps.")
        }
        result.append(try encodedRange(range))
        end = NSMaxRange(range)
      }
      return result as CFArray
    }
    throw NativeError(
      "invalid_argument",
      "Invalid AX argument. Check computer.actionSchema(name) for its exact shape.")
  }
}

struct SemanticAction {
  let name: String
  let role: String?
  let attribute: String?
  let types: [SemanticValue]
  private let choices: [String]

  init(_ name: String) throws {
    guard !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
      throw NativeError("invalid_argument", "Pass an exact name from computer.actions(element).")
    }
    self.name = name
    let parts = name.components(separatedBy: ".")
    guard parts.count == 3, parts[2] == "Set", !parts[0].isEmpty, !parts[1].isEmpty else {
      role = nil
      attribute = nil
      types = []
      choices = []
      return
    }
    role = parts[0]
    attribute = parts[1]
    var options = [String]()
    let dynamic: [SemanticValue] = [.text, .number, .flag, .point, .size, .range]
    switch parts[1] {
    case "AXFocused", "AXMain", "AXMinimized", "AXExpanded", "AXDisclosing", "AXSelected",
      "AXElementBusy", "AXEnabled", "AXFrontmost", "AXHidden":
      types = [.flag]
    case "AXTitle", "AXSelectedText": types = [.text]
    case "AXPosition": types = [.point]
    case "AXSize": types = [.size]
    case "AXSelectedTextRange", "AXVisibleCharacterRange": types = [.range]
    case "AXSelectedTextRanges": types = [.ranges]
    case "AXOrientation":
      types = [.text]
      options = [
        kAXHorizontalOrientationValue, kAXVerticalOrientationValue, kAXUnknownOrientationValue,
      ]
    case "AXSortDirection":
      types = [.text]
      options = [
        kAXAscendingSortDirectionValue, kAXDescendingSortDirectionValue,
        kAXUnknownSortDirectionValue,
      ]
    case "AXFocusedUIElement", "AXFocusedWindow", "AXFocusedApplication", "AXMainWindow",
      "AXSelectedChildren", "AXSelectedRows", "AXSelectedColumns", "AXSelectedCells",
      "AXChildren", "AXChildrenInNavigationOrder", "AXParent", "AXWindow", "AXWindows",
      "AXTopLevelUIElement":
      throw NativeError("unsupported", "AX object references cannot be passed to computer.perform.")
    case "AXFrame", "AXMakeScreenRectVisible":
      throw NativeError(
        "unsupported",
        "A native rectangle is not an AX argument. Use the exposed position or size action.")
    case "AXValue":
      switch parts[0] {
      case "AXTextField", "AXTextArea", "AXComboBox", "AXStaticText": types = [.text]
      case "AXSlider", "AXStepper", "AXIncrementor": types = [.number, .text]
      case "AXCheckBox", "AXRadioButton", "AXSwitch": types = [.flag, .number]
      case "AXProgressIndicator": types = [.number]
      default: types = dynamic
      }
    default: types = dynamic
    }
    choices = options
  }

  var parameters: JSON {
    var argument: JSON
    if types.isEmpty {
      argument = ["type": "null"]
    } else if types.count == 1 {
      argument = types[0].schema
    } else {
      argument = [
        "oneOf": types.map(\.schema),
        "description": "Match the control's current AX type and limits.",
      ]
    }
    if attribute == "AXFocused" { argument["const"] = true }
    if !choices.isEmpty { argument["enum"] = choices }
    if types == [.range] {
      argument["description"] = "UTF-16 units. Length zero places the insertion point."
    }
    if attribute == "AXPosition" {
      argument["description"] = "Global points from the upper-left of the main display."
    }
    return [
      "type": "object", "additionalProperties": false, "properties": ["argument": argument],
      "required": attribute == nil ? [] : ["argument"],
    ]
  }

  func encode(_ argument: Any?) throws -> CFTypeRef? {
    guard attribute != nil else {
      guard argument == nil || argument is NSNull else {
        throw NativeError(
          "invalid_argument", "Native AX actions accept only an omitted argument or null.")
      }
      return nil
    }
    guard let argument, !(argument is NSNull) else {
      throw NativeError("invalid_argument", "An AX write requires a non-null argument.")
    }
    let raw = try SemanticValue.encode(argument)
    guard let kind = SemanticValue.nativeType(raw), types.contains(kind),
      attribute != "AXFocused" || (raw as? Bool) == true,
      choices.isEmpty || choices.contains(raw as? String ?? "")
    else {
      throw NativeError("invalid_argument", "Argument does not match computer.actionSchema(name).")
    }
    return raw
  }

  // For polymorphic attributes, only an actual live value establishes the type.
  func liveType(_ current: CFTypeRef?) -> SemanticValue? {
    guard let current else { return types.count == 1 ? types.first : nil }
    guard let kind = SemanticValue.nativeType(current), types.contains(kind) else { return nil }
    return kind
  }
}

extension SemanticAction {
  func writable(status: AXError, flag: Bool) throws -> Bool {
    guard let attribute else { return false }
    if status == .success { return flag }
    if status == .attributeUnsupported { return false }
    if status == .invalidUIElement { throw NativeError.stale }
    if status == .apiDisabled {
      throw NativeError(
        "permission_required", "Allow Accessibility in System Settings.",
        meta: ["requiredGrant": "accessibility"])
    }
    // AppKit lists informational metadata even on controls that have no setter
    // for it. AXAttributeConstants.h defines AXDescription as read-only and
    // NSAccessibilityProtocols.h exposes the activation point for hit testing.
    // AppKit returns kAXErrorFailure when probed for these absent setters.
    // Preserve an explicitly advertised custom setter and all other failures.
    if status == .failure && [kAXDescriptionAttribute, "AXActivationPoint"].contains(attribute) {
      return false
    }
    throw NativeError(
      "incomplete", "\(attribute.debugDescription) writability unavailable (\(status.rawValue)).")
  }

  static func defaultName(in advertised: [String]) throws -> String {
    guard let name = [kAXPressAction, kAXPickAction].first(where: advertised.contains) else {
      throw NativeError(
        "not_actionable", "No default action was sent. Inspect computer.actions(element).")
    }
    return name
  }

  func validateWindow(_ value: CFTypeRef, current: CGRect, displays: [CGRect]) throws {
    guard CFGetTypeID(value) == AXValueGetTypeID() else { throw NativeError.invalid }
    var proposed = current
    let decoded: Bool
    if attribute == kAXPositionAttribute {
      decoded = AXValueGetValue(value as! AXValue, .cgPoint, &proposed.origin)
    } else {
      decoded = AXValueGetValue(value as! AXValue, .cgSize, &proposed.size)
    }
    // Global coordinates can be negative on secondary displays. Validate the
    // window against their actual layout, without clamping or changing units.
    guard decoded, !proposed.isEmpty,
      displays.contains(where: { !$0.intersection(proposed).isEmpty })
    else {
      throw NativeError(
        "out_of_bounds", "Use window geometry that intersects a connected display in global points."
      )
    }
  }

  func validateWrite(_ value: CFTypeRef, read: (String) throws -> CFTypeRef?) throws {
    guard let attribute, let kind = try liveType(read(attribute)),
      kind == SemanticValue.nativeType(value)
    else {
      throw NativeError(
        "invalid_argument",
        "AX type does not match this control. Observe it and inspect computer.actions(element).")
    }
    switch attribute {
    case kAXValueAttribute:
      if let allowed = try read(kAXAllowedValuesAttribute) {
        guard let list = allowed as? [AnyObject],
          list.contains(where: { SemanticValue.nativeType($0) == kind && CFEqual(value, $0) })
        else {
          throw NativeError(
            "out_of_bounds", "The value is outside AXAllowedValues for this control.")
        }
      }
      if let proposed = SemanticValue.finite(value) {
        for name in [kAXMinValueAttribute, kAXMaxValueAttribute] {
          guard let limit = try read(name) else { continue }
          guard let bound = SemanticValue.finite(limit),
            name == kAXMinValueAttribute ? proposed >= bound : proposed <= bound
          else {
            throw NativeError("out_of_bounds", "The value does not satisfy this control's \(name).")
          }
        }
      }
    case kAXSelectedTextRangeAttribute, kAXVisibleCharacterRangeAttribute,
      kAXSelectedTextRangesAttribute:
      let ranges = (value as? [AnyObject]) ?? [value]
      guard let original = try read(kAXValueAttribute) as? String else {
        throw NativeError(
          "incomplete", "Cannot verify the UTF-16 range against the control text. Observe again.")
      }
      for raw in ranges {
        guard let range = SemanticValue.rangeValue(raw),
          SemanticSelection.valid(range, in: original)
        else {
          throw NativeError(
            "out_of_bounds", "Use whole characters and UTF-16 offsets within the control text.")
        }
      }
    default: break
    }
  }
}
