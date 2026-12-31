import AppKit
import ApplicationServices

typealias JSON = [String: Any]

// Code Mode's per-cell in-flight budget also applies at the helper boundary.
let cellByteLimit = 32 * 1024 * 1024

struct NativeError: Error {
  let code: String
  let message: String
  let meta: JSON
  init(_ code: String, _ message: String, meta: JSON = [:]) {
    self.code = code
    self.message = message
    self.meta = meta
  }

  func withEffect(_ effect: JSON) -> NativeError {
    var fields = meta
    fields["effect"] = effect
    return NativeError(code, message, meta: fields)
  }

  static let cancelled = NativeError(
    "cancelled", "Desktop request cancelled. Check any submitted effects before continuing.")
  static let stale = NativeError(
    "stale_observation", "This observation no longer identifies that object. Observe again.")
  static let exhausted = NativeError(
    "resource_exhausted",
    "Desktop data exceeds the cell budget. Request a smaller image or subtree.")
  static let invalid = NativeError(
    "invalid_argument", "Invalid native request. Check the method and its arguments.")
}

struct NativeTarget {
  let app: NSRunningApplication
  let appAX: AXUIElement
  let window: AXUIElement?
  let windowID: CGWindowID?
  let bounds: CGRect?
  let identity: JSON
  let displays: [DisplayGeometry]
  var pid: pid_t { app.processIdentifier }

  func sameObject(as other: NativeTarget) -> Bool {
    guard !app.isTerminated, app == other.app,
      NSDictionary(dictionary: identity).isEqual(to: other.identity)
    else { return false }
    switch (window, other.window) {
    case (nil, nil): return true
    case (let lhs?, let rhs?): return CFEqual(lhs, rhs)
    default: return false
    }
  }
}

struct AXSample {
  let nodes: [JSON]
  let elements: [Int: AXUIElement]
  let traversalComplete: Bool
  let notes: [String]
  let focusedIndex: Int?
}

func axAttribute(_ element: AXUIElement, _ name: String) throws -> CFTypeRef? {
  var value: CFTypeRef?
  let status = AXUIElementCopyAttributeValue(element, name as CFString, &value)
  switch status {
  case .success: return value
  case .attributeUnsupported, .noValue: return nil
  case .invalidUIElement:
    throw NativeError(
      "stale_target", "The accessibility object was destroyed. Select the target again.")
  case .apiDisabled:
    throw NativeError(
      "permission_required", "Enable Accessibility for Pulsara in System Settings.",
      meta: ["requiredGrant": "accessibility"])
  default:
    throw NativeError("native_error", "Could not read \(name) (AXError \(status.rawValue)).")
  }
}

func axBounds(_ element: AXUIElement) throws -> CGRect {
  try axBounds(
    position: axAttribute(element, kAXPositionAttribute),
    size: axAttribute(element, kAXSizeAttribute))
}

func axBounds(position: CFTypeRef?, size: CFTypeRef?) throws -> CGRect {
  var rect = CGRect.zero
  guard let position, let size,
    CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID(),
    AXValueGetValue(position as! AXValue, .cgPoint, &rect.origin),
    AXValueGetValue(size as! AXValue, .cgSize, &rect.size),
    rect.origin.x.isFinite, rect.origin.y.isFinite,
    rect.width.isFinite, rect.height.isFinite, rect.width > 0, rect.height > 0
  else { throw NativeError("incomplete", "The element does not expose usable bounds.") }
  return rect
}

func rectJSON(_ rect: CGRect) -> JSON {
  ["x": rect.origin.x, "y": rect.origin.y, "width": rect.width, "height": rect.height]
}
