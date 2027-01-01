import ApplicationServices
import Foundation

private struct AXWindowFrame {
  let ref: JSON?
  let frame: CGRect?
}

private struct AXVisit {
  let element: AXUIElement
  let depth: Int
  let parent: Int?
  let ordinal: Int
  let siblings: Int
  let window: AXWindowFrame?
  let visible: Bool?
  var selectedByParent = false

  var location: String {
    if let parent { return "[\(parent)] child \(ordinal)" }
    return "root"
  }
}

private struct AXReadResult {
  var nodes = [JSON]()
  var elements = [Int: AXUIElement]()
  // Only gaps in traversal can hide entire candidates. Missing attributes
  // remain unknown on the affected node, for the locator to evaluate.
  var notes = [String]()
  var fieldIssues = [String]()
  var bytes = 0

  mutating func append(_ row: JSON, element: AXUIElement) throws {
    bytes += try JSONSerialization.data(withJSONObject: row).count
    guard bytes <= cellByteLimit else { throw NativeError.exhausted }
    nodes.append(row)
    elements[nodes.count] = element
  }

  func sample() -> AXSample {
    let focused = nodes.filter { ($0["state"] as? JSON)?["focused"] as? Bool == true }
    return AXSample(
      nodes: nodes, elements: elements, traversalComplete: notes.isEmpty, notes: notes + fieldIssues,
      focusedIndex: focused.count == 1 ? focused[0]["index"] as? Int : nil)
  }
}

extension Driver {
  private func windowFrame(_ window: AXUIElement, in target: NativeTarget) -> AXWindowFrame {
    let ref = windows.windowIdentity(window, in: target)
    let frame =
      target.window.map { CFEqual($0, window) } == true ? target.bounds : try? axBounds(window)
    return AXWindowFrame(ref: ref, frame: frame)
  }

  // Retain the native child order even if an AX provider fails to return its
  // entire list. Isolate failures at the original indices, without placeholders
  // that could later be used as references. A nil list means the caller's
  // depth bound excluded a nonempty branch.
  private func axChildren(
    _ element: AXUIElement, limit: Int?, index: Int,
    atDepthLimit: Bool,
    notes: inout [String]
  ) throws -> [AXUIElement?]? {
    var count = 0
    let key = kAXChildrenAttribute as CFString
    let countStatus = AXUIElementGetAttributeValueCount(element, key, &count)
    if countStatus == .attributeUnsupported || countStatus == .noValue { return [] }
    guard countStatus == .success, count >= 0 else {
      if let all = try axAttribute(element, kAXChildrenAttribute) as? [AnyObject] {
        return all.map(axAsElement)
      }
      notes.append("[\(index)] AXChildren count unavailable (\(countStatus.rawValue)).")
      return []
    }
    guard count > 0 else { return [] }
    if atDepthLimit { return nil }
    let end = min(count, limit ?? count)
    if end < count { notes.append("[\(index)] AXChildren after \(end) omitted by maxElements.") }
    guard end > 0 else { return [] }
    // A child list alone must fit the physical per-cell budget.
    guard end <= cellByteLimit / MemoryLayout<AXUIElement?>.stride else {
      throw NativeError.exhausted
    }
    var values: CFArray?
    let status = AXUIElementCopyAttributeValues(element, key, 0, end, &values)
    if status == .success, let values, CFArrayGetCount(values) == end {
      return (values as [AnyObject]).map(axAsElement)
    }
    guard status == .failure else {
      notes.append("[\(index)] AXChildren changed or could not be read (\(status.rawValue)).")
      return []
    }
    var children = [AXUIElement?]()
    for position in 0..<end {
      try check()
      var single: CFArray?
      let status = AXUIElementCopyAttributeValues(element, key, position, 1, &single)
      if status == .success, let single, CFArrayGetCount(single) == 1 {
        children.append(axAsElement((single as [AnyObject])[0]))
      } else {
        children.append(nil)
      }
    }
    return children
  }

  // AXUIElementCopyElementAtPosition is ordered across the entire process.
  // Walk only the selected window's unambiguous branch, even when an AX
  // parent points back to a popup's opener. Never read values to resolve a hit.
  func hitInCoveredWindow(_ window: AXUIElement, at point: CGPoint, pid: pid_t) throws -> AXUIElement {
    let uncertain = NativeError("incomplete", "Cannot verify a unique hit in this window. Check computer.windows() for a separate dialog or popup.")
    var node = window
    var seen = Set<AXUIElement>()
    while seen.insert(node).inserted {
      try check()
      var notes = [String]()
      guard let children = try axChildren(
        node, limit: nil, index: 0, atDepthLimit: false, notes: &notes
      ), notes.isEmpty else { throw uncertain }
      var next: AXUIElement?
      for child in children {
        try check()
        guard let child, axHasPID(child, pid) else { throw uncertain }
        let kind = try AXKind(child)
        if kind.isWindow {
          throw NativeError("obstructed", "Check the attached window before targeting its parent.")
        }
        guard try axBounds(child).contains(point) else { continue }
        guard !kind.secure else { throw secureField }
        guard next == nil else { throw uncertain }
        next = child
      }
      guard let next else { return node }
      node = next
    }
    throw uncertain
  }

  private func descendants(
    of visit: AXVisit, node: AXNode, index: Int, target: NativeTarget,
    frame: AXWindowFrame?, limit: Int?, atDepthLimit: Bool,
    notes: inout [String]
  ) throws -> [AXVisit] {
    var children = [AXUIElement?]()
    do {
      guard
        let listed = try axChildren(
          visit.element, limit: limit, index: index,
          atDepthLimit: atDepthLimit, notes: &notes)
      else {
        notes.append("[\(index)] children omitted by maxDepth.")
        return []
      }
      children = listed
    } catch let error as NativeError where error.isPartialAXRead {
      notes.append("[\(index)] AXChildren unavailable. \(error.message)")
    }
    // Some AX providers expose windows and menus separately from AXChildren.
    if node.kind.role == kAXApplicationRole {
      do {
        if let listed = try axAttribute(target.appAX, kAXWindowsAttribute) as? [AnyObject] {
          children += listed.map(axAsElement)
        }
      } catch let error as NativeError where error.isPartialAXRead {
        notes.append("[\(index)] AXWindows unavailable. \(error.message)")
      }
    }
    if visit.depth == 0
      && (node.kind.role == kAXApplicationRole
        || target.window.map({ CFEqual($0, visit.element) }) == true)
    {
      do {
        if let menu = try scopedMenuBar(target) { children.append(menu) }
      } catch let error as NativeError where error.isPartialAXRead || error.code == "wrong_focus" {
        notes.append("[\(index)] AXMenuBar unavailable. \(error.message)")
      }
    }
    var seen = Set<AXUIElement>()
    children = children.filter { child in child.map { seen.insert($0).inserted } ?? true }
    if atDepthLimit {
      if !children.isEmpty { notes.append("[\(index)] children omitted by maxDepth.") }
      return []
    }
    let counts = [kAXRowCountAttribute, kAXARIARowCountAttribute].compactMap {
      node.values[$0] as? Int
    }
    var exposed = children.count
    if !counts.isEmpty, limit.map({ $0 >= children.count }) ?? true,
      let rows = try? axAttribute(visit.element, kAXRowsAttribute) as? [AnyObject]
    {
      // Table headers, columns and scrollbars are also AXChildren. They cannot
      // substitute for data rows missing from a virtualized provider.
      exposed = Set(rows.compactMap(axAsElement)).intersection(seen).count
    }
    if counts.contains(where: { $0 < 0 || $0 > exposed }) {
      notes.append("[\(index)] Virtualized AX rows are not fully exposed.")
    }
    guard !children.isEmpty else { return [] }
    let visible = (try? axAttribute(visit.element, kAXVisibleChildrenAttribute) as? [AnyObject])
      .map { Set($0.compactMap(axAsElement)) }
    // Compare identities only. Never traverse an indirect AXSelectedChildren
    // reference or read a label outside the ordinary scoped traversal.
    let selected = (node.values[kAXSelectedChildrenAttribute] as? [AnyObject])
      .map { Set($0.compactMap(axAsElement)) }
    var next = [AXVisit]()
    for (offset, child) in children.enumerated() {
      guard let child else {
        notes.append("[\(index)] child \(offset + 1) is unreadable.")
        continue
      }
      next.append(
        AXVisit(
          element: child, depth: visit.depth + 1, parent: index,
          ordinal: offset + 1, siblings: children.count, window: frame,
          visible: visit.visible == false ? false : visible?.contains(child),
          selectedByParent: selected?.contains(child) == true))
    }
    return next
  }

  private func observeNode(
    _ visit: AXVisit, node: AXNode, frame: AXWindowFrame?,
    focus: AXUIElement?, details: Bool, target: NativeTarget,
    result: inout AXReadResult
  ) throws {
    let element = visit.element
    let index = result.nodes.count + 1
    let parentRole = visit.parent.flatMap { result.nodes[$0 - 1]["role"] as? String }
    let text = node.kind.hasText && !node.kind.secure
    if !node.failed.isEmpty {
      let issue = "[\(index)] Could not read \(node.failed.joined(separator: ", "))."
      let counts = [kAXRowCountAttribute, kAXARIARowCountAttribute, kAXARIASetSizeAttribute]
      if node.failed.contains(where: counts.contains) {
        result.notes.append(issue)
      } else {
        result.fieldIssues.append(issue)
      }
    }
    var row = node.project(
      index: index, parent: visit.parent, parentRole: parentRole,
      window: frame?.ref, frame: frame?.frame, focused: focus.map { CFEqual($0, element) },
      visible: visit.visible, details: details, label: node.label(for: element, pid: target.pid),
      valueWritable: text ? axSettable(element, kAXValueAttribute) : nil,
      selectionWritable: text ? axSettable(element, kAXSelectedTextRangeAttribute) : nil,
      selectedByParent: visit.selectedByParent)
    if details && !node.kind.secure {
      do {
        let actions = try actionList(element)
        row["actions"] = actions.names
        if let issue = actions.issue {
          row["actionsPartial"] = true
          result.fieldIssues.append("[\(index)] \(issue)")
        }
      } catch let error as NativeError where error.isPartialAXRead {
        result.fieldIssues.append("[\(index)] AX actions unavailable. \(error.message)")
      }
    }
    try result.append(row, element: element)
  }

  func tree(_ target: NativeTarget, root: AXUIElement?, options: JSON) throws -> AXSample {
    try check()
    try windows.check(target)
    let details = options["details"] as? Bool == true
    let menus = options["includeMenus"] as? Bool == true
    let maxDepth = options["maxDepth"] as? Int
    let maxElements = options["maxElements"] as? Int
    let start = root ?? target.window ?? target.appAX
    var initial: AXWindowFrame?
    if let root {
      try checkElement(root, in: target)
      if let owner = try axEnclosingWindow(root, pid: target.pid) {
        initial = windowFrame(owner, in: target)
      }
    }
    var result = AXReadResult()
    let focus = axAsElement(try? axAttribute(target.appAX, kAXFocusedUIElementAttribute))
    var seen = Set<AXUIElement>()
    var pending = [
      AXVisit(
        element: start, depth: 0, parent: nil, ordinal: 1,
        siblings: 1, window: initial, visible: nil)
    ]
    while let visit = pending.popLast() {
      try check()
      let element = visit.element
      guard seen.insert(element).inserted else { continue }
      if let maxElements, result.nodes.count >= maxElements {
        result.notes.append("\(visit.location) and following nodes omitted by maxElements.")
        break
      }
      guard axHasPID(element, target.pid) else {
        result.notes.append(
          "\(visit.location) omitted because the owning process differs or is unknown.")
        continue
      }
      do {
        let kind = try AXKind(element)
        var frame = visit.window
        if kind.role == kAXApplicationRole && visit.depth != 0 {
          result.notes.append("\(visit.location) has unexpected application parentage.")
          continue
        }
        if kind.isWindow {
          if let selected = target.window, !CFEqual(selected, element) { continue }
          frame = windowFrame(element, in: target)
        } else if kind.role == kAXMenuBarRole {
          if target.window != nil {
            guard let menu = try scopedMenuBar(target), CFEqual(menu, element) else { continue }
          }
          frame = nil
        } else if let selected = target.window, frame != nil,
          let top = try axAttribute(element, kAXTopLevelUIElementAttribute), !CFEqual(top, selected)
        {
          result.notes.append("\(visit.location) belongs to another AX window. Inspect this window with a screenshot for coordinate input.")
          continue
        }
        let node = try AXNode.read(element, kind: kind, details: details)
        try observeNode(
          visit, node: node, frame: frame, focus: focus, details: details,
          target: target, result: &result)
        let index = result.nodes.count
        if let size = node.values[kAXARIASetSizeAttribute] as? Int,
          size < 0 || size > visit.siblings
        {
          result.notes.append("[\(index)] AX set is only partially exposed.")
        }
        if kind.secure || (!menus && [kAXMenuBarItemRole, kAXMenuRole].contains(kind.role)) {
          continue
        }
        let children = try descendants(
          of: visit, node: node, index: index, target: target,
          frame: frame, limit: maxElements.map { $0 - index },
          atDepthLimit: maxDepth == visit.depth, notes: &result.notes)
        pending.append(contentsOf: children.reversed())
      } catch let error as NativeError where error.isPartialAXRead {
        result.notes.append("\(visit.location) unreadable. \(error.message)")
      }
    }
    try check()
    try windows.check(target)
    guard !result.nodes.isEmpty else {
      throw NativeError("incomplete", result.notes.joined(separator: " "))
    }
    return result.sample()
  }

  func elementAt(_ target: NativeTarget, point: CGPoint) throws -> (AXSample, JSON?) {
    try windows.check(target)
    var result = AXReadResult()
    var receiver: JSON?
    do {
      if let hit = try hitTest(point, in: target, purpose: .control), let window = target.window {
        let kind = try AXKind(hit)
        let node = try AXNode.read(hit, kind: kind, details: false)
        let visit = AXVisit(
          element: hit, depth: 0, parent: nil, ordinal: 1, siblings: 1,
          window: windowFrame(window, in: target), visible: true)
        let focus = axAsElement(try? axAttribute(target.appAX, kAXFocusedUIElementAttribute))
        try observeNode(
          visit, node: node, frame: visit.window, focus: focus, details: false,
          target: target, result: &result)
        try checkElement(hit, in: target)
      }
    } catch let error as NativeError where error.isPartialAXRead || error.code == "obstructed" {
      result = AXReadResult()
      result.notes.append(error.message)
      receiver = error.meta["receiverWindow"] as? JSON
    }
    try check()
    try windows.check(target)
    return (result.sample(), receiver)
  }
}

extension NativeError {
  fileprivate var isPartialAXRead: Bool {
    ["native_error", "incomplete", "stale_target", "stale_observation"].contains(code)
  }
}
