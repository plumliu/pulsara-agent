import AppKit
import ApplicationServices

typealias Frame = (width: Int, height: Int, region: CGRect)

struct Snapshot {
  let target: NativeTarget
  let tree: AXSample?
  let image: Frame?

  func element(_ index: Int) throws -> (AXUIElement, JSON) {
    guard let tree, let element = tree.elements[index], index > 0, index <= tree.nodes.count,
      tree.nodes[index - 1]["index"] as? Int == index
    else { throw NativeError.stale }
    return (element, tree.nodes[index - 1])
  }
}

extension Driver {
  private func cached(_ ref: JSON) throws -> (Snapshot, AXUIElement, JSON) {
    guard let id = ref["observationId"] as? String, let index = ref["index"] as? Int,
      let sample = session.samples[id]
    else { throw NativeError.stale }
    let (element, node) = try sample.element(index)
    return (sample, element, node)
  }

  func reference(_ ref: JSON, in target: NativeTarget) throws -> AXUIElement {
    let (snapshot, element, node) = try cached(ref)
    guard snapshot.target.sameObject(as: target), axHasPID(element, target.pid) else {
      throw NativeError.stale
    }
    if let role = node["nativeRole"] as? String,
      try axAttribute(element, kAXRoleAttribute) as? String != role
    {
      throw NativeError.stale
    }
    if let identifier = node["identifier"] as? String,
      try axAttribute(element, kAXIdentifierAttribute) as? String != identifier
    {
      throw NativeError.stale
    }
    if target.window == nil, let old = node["window"] as? JSON {
      guard let owner = try axEnclosingWindow(element, pid: target.pid),
        let live = windows.windowIdentity(owner, in: target),
        NSDictionary(dictionary: old).isEqual(to: live)
      else { throw NativeError.stale }
    }
    return element
  }

  func originalValue(_ value: Any, element: AXUIElement) throws -> String? {
    guard let ref = value as? JSON else { throw NativeError.invalid }
    let (_, original, node) = try cached(ref)
    guard CFEqual(original, element) else { throw NativeError.stale }
    return node["value"] as? String
  }

  func frame(_ observationID: String, in target: NativeTarget) throws -> Frame? {
    guard let snapshot = session.samples[observationID],
      snapshot.target.sameObject(as: target), target.window != nil, target.bounds != nil,
      snapshot.target.bounds == target.bounds, snapshot.target.windowID == target.windowID,
      snapshot.target.displays == target.displays, snapshot.tree != nil || snapshot.image != nil
    else { throw NativeError.stale }
    try windows.check(target)
    return snapshot.image
  }

  private func mappedRows(_ current: AXSample, previous: Snapshot?, target: NativeTarget) -> [JSON]
  {
    guard let previous, previous.target.sameObject(as: target), let baseline = previous.tree
    else { return current.nodes }
    // Only the platform's actual AX object identity establishes continuity.
    var indexes: [AXUIElement: Int] = [:]
    for (index, element) in baseline.elements {
      indexes[element] = indexes[element] == nil ? index : 0
    }
    return current.nodes.map { row in
      var node = row
      if let index = node["index"] as? Int, let element = current.elements[index],
        let prior = indexes[element], prior > 0
      {
        node["previousIndex"] = prior
      }
      return node
    }
  }

  func sample(_ data: JSON, target: NativeTarget, id: String) async throws -> JSON {
    guard let options = data["options"] as? JSON, let readTree = options["tree"] as? Bool,
      session.samples[id] == nil
    else { throw NativeError.invalid }
    let screenshot = options["screenshot"]
    let capture = screenshot as? JSON ?? ((screenshot as? Bool == true) ? [:] : nil)
    guard capture == nil || target.window != nil else {
      throw NativeError("unsupported", "Select a specific window before requesting a screenshot.")
    }
    let root = try data["root"].map { try resolveElement($0, in: target) }
    let originalFocus = try? WindowFocus(target)
    var fields: JSON = [:]
    var issues: [String] = []
    var observed: AXSample?
    var frame: Frame?
    if readTree {
      do {
        if target.window == nil {
          fields["windows"] = try windows.list(target, observationId: id).rows
        }
        let result = try tree(target, root: root, options: options)
        let previous = (data["previousObservationId"] as? String).flatMap { session.samples[$0] }
        fields["nodes"] = mappedRows(result, previous: previous, target: target)
        fields["focusedIndex"] = result.focusedIndex as Any? ?? NSNull()
        observed = result
        issues.append(contentsOf: result.notes)
      } catch let error as NativeError
        where ["incomplete", "unavailable", "unsupported", "native_error"].contains(error.code)
      {
        issues.append(error.message)
      }
    }
    if let capture {
      try check()
      let crop = try root.map(axBounds)
      do {
        let result = try await windows.capture(target, options: capture, root: crop, check: check)
        guard let image = result["frame"] as? JSON, let width = image["width"] as? Int,
          let height = image["height"] as? Int, let region = image["region"] as? JSON,
          let x = region["x"] as? CGFloat, let y = region["y"] as? CGFloat,
          let w = region["width"] as? CGFloat, let h = region["height"] as? CGFloat,
          let encoded = result["pngBase64"] as? String
        else { throw NativeError("native_error", "ScreenCaptureKit returned no usable frame.") }
        if let root, try axBounds(root) != crop { throw NativeError.stale }
        frame = (width, height, CGRect(x: x, y: y, width: w, height: h))
        fields["pngBase64"] = encoded
        fields["frame"] = image
      } catch let error as NativeError
        where observed != nil
        && ["incomplete", "unavailable", "unsupported", "permission_required", "native_error"]
          .contains(error.code)
      {
        issues.append(error.message)
        fields["requiredGrant"] = error.meta["requiredGrant"]
      }
    }
    try check()
    try windows.check(target)
    if let root { try checkElement(root, in: target) }
    guard originalFocus == (try? WindowFocus(target)) else {
      throw NativeError(
        "interference", "Focus changed during observation. Check the target and observe again.",
        meta: ["interference": ["focus"]])
    }
    fields["focusedWindow"] =
      originalFocus?.window.flatMap {
        windows.windowIdentity($0, in: target)
      } as Any? ?? NSNull()
    fields["complete"] =
      (!readTree || observed?.complete == true) && (capture == nil || frame != nil)
    fields["issues"] = issues
    session.samples[id] = Snapshot(target: target, tree: observed, image: frame)
    return fields
  }

  func hit(_ data: JSON, target: NativeTarget, id: String) throws -> JSON {
    guard let point = data["point"] as? JSON, session.samples[id] == nil else {
      throw NativeError.invalid
    }
    let (result, receiver) = try elementAt(target, point: resolvePoint(point, in: target))
    try windows.check(target)
    try check()
    session.samples[id] = Snapshot(target: target, tree: result, image: nil)
    var reply: JSON = [
      "node": result.nodes.first as Any? ?? NSNull(), "complete": result.complete,
      "issues": result.notes,
    ]
    reply["receiverWindow"] = receiver
    return reply
  }
}
