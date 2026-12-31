import ApplicationServices
import Foundation

// Both lists are live AX facts. Missing inventory is different from an empty list.
private func axNames(_ element: AXUIElement, actions: Bool) throws -> [String] {
  var result: CFArray?
  let status =
    actions
    ? AXUIElementCopyActionNames(element, &result)
    : AXUIElementCopyAttributeNames(element, &result)
  switch status {
  case .success:
    guard let names = result as? [String] else {
      throw NativeError(
        "incomplete", "AX returned an invalid list of \(actions ? "actions" : "attributes").")
    }
    return names
  case .actionUnsupported where actions: return []
  case .invalidUIElement: throw NativeError.stale
  case .apiDisabled:
    throw NativeError(
      "permission_required", "Allow Accessibility in System Settings.",
      meta: ["requiredGrant": "accessibility"])
  default:
    throw NativeError(
      "incomplete", "AX \(actions ? "actions" : "attributes") unavailable (\(status.rawValue)).")
  }
}

extension Driver {
  func actionList(_ element: AXUIElement) throws -> (names: [String], issue: String?) {
    guard try !axProtected(element) else {
      throw NativeError(
        "secure_input", "Protected controls require user input. Use computer.handoff().")
    }
    var gaps = [String]()
    func namesFor(_ actions: Bool) throws -> [String] {
      do { return try axNames(element, actions: actions) } catch let error as NativeError
        where error.code == "incomplete"
      {
        gaps.append(error.message)
        return []
      }
    }
    var names = try namesFor(true).filter { name in
      guard let action = try? SemanticAction(name) else { return false }
      return action.attribute == nil
    }
    let fields = try namesFor(false)
    let role = try AXKind(element).role
    for field in fields {
      // Both the tree walker and the individual actions query check the
      // desktop per element. Stay cancellable between its attribute queries.
      if Task.isCancelled { throw NativeError.cancelled }
      guard let setter = try? SemanticAction("\(role).\(field).Set"),
        setter.attribute == field, setter.role == role
      else { continue }
      do {
        let (status, writable) = axWritability(element, field)
        guard try setter.writable(status: status, flag: writable) else { continue }
        let current = try axAttribute(element, field)
        if setter.liveType(current) != nil {
          names.append(setter.name)
        } else if current == nil {
          gaps.append("\(field.debugDescription) has no current type.")
        }
      } catch let error as NativeError
        where error.code == "native_error" || error.code == "incomplete"
      {
        gaps.append(error.code == "native_error" ? error.message.debugDescription : error.message)
      }
    }
    return (names, gaps.isEmpty ? nil : "Incomplete AX action list. " + gaps.joined(separator: " "))
  }

  func semantic(_ method: String, _ args: [Any], target: NativeTarget?) throws -> JSON {
    if method == "actionSchema" {
      guard args.count == 1, let name = args[0] as? String else { throw NativeError.invalid }
      return ["parameters": try SemanticAction(name).parameters]
    }
    guard let target, let ref = args.first else { throw NativeError.invalid }
    if method == "actions" {
      guard args.count == 1 else { throw NativeError.invalid }
      let element = try resolveElement(ref, in: target)
      let list = try actionList(element)
      try checkElement(element, in: target)
      return [
        "actions": list.names, "complete": list.issue == nil,
        "issues": [list.issue].compactMap { $0 },
      ]
    }

    var effect = WindowEffect(nil)
    do {
      // Validate the name and static shape before any element lookup. perform
      // never accepts a missing name, even when the element has a default action.
      var requested: SemanticAction?
      var value: CFTypeRef?
      if method == "perform" {
        guard (2...3).contains(args.count), let name = args[1] as? String else {
          throw NativeError(
            "invalid_argument", "Pass an exact name from computer.actions(element).")
        }
        let action = try SemanticAction(name)
        value = try action.encode(args.count == 3 ? args[2] : nil)
        requested = action
      }
      let element = try resolveElement(ref, in: target)
      let action: SemanticAction
      var selection: VerifiedSelection?
      if let requested {
        action = requested
      } else if method == "invoke", args.count == 1 {
        let names = try axNames(element, actions: true)
        action = try SemanticAction(SemanticAction.defaultName(in: names))
      } else if method == "setValue", args.count == 2 {
        let role = try AXKind(element).role
        action = try SemanticAction("\(role).AXValue.Set")
        guard action.attribute == kAXValueAttribute else { throw NativeError.invalid }
        value = try action.encode(args[1])
      } else if method == "selectText", (2...3).contains(args.count), let text = args[1] as? String
      {
        guard let options = args.count == 3 ? args[2] as? JSON : [:] else {
          throw NativeError.invalid
        }
        guard let original = try originalValue(ref, element: element) else {
          throw NativeError(
            "incomplete", "The original text is unavailable. Observe a readable text control.")
        }
        let expected = try SemanticSelection(original: original, text: text, options: options)
        let role = try AXKind(element).role
        action = try SemanticAction("\(role).AXSelectedTextRange.Set")
        guard action.attribute == kAXSelectedTextRangeAttribute else { throw NativeError.invalid }
        value = try SemanticValue.encodedRange(expected.range)
        selection = VerifiedSelection(
          targetIdentity: target.identity, element: element, selection: expected)
      } else {
        throw NativeError.invalid
      }

      if let field = action.attribute, let value {
        let role = try AXKind(element).role
        guard let expected = action.role, role.utf16.elementsEqual(expected.utf16),
          try axNames(element, actions: false).contains(where: {
            $0.utf16.elementsEqual(field.utf16)
          }),
          axSettable(element, field) == true
        else {
          throw NativeError(
            "not_actionable",
            "The role or writable attribute is unavailable. Inspect computer.actions(element).")
        }
        try action.validateWrite(value) { key in
          let current = try axAttribute(element, key)
          if key == kAXValueAttribute { try selection?.selection.checkValue(current as? String) }
          return current
        }
        if role == kAXWindowRole && (field == kAXPositionAttribute || field == kAXSizeAttribute) {
          try action.validateWindow(
            value, current: axBounds(element), displays: target.displays.map(\.bounds))
        }
      } else {
        guard action.attribute == nil,
          try axNames(element, actions: true).contains(where: {
            $0.utf16.elementsEqual(action.name.utf16)
          })
        else {
          throw NativeError(
            "not_actionable",
            "The exact action is unavailable. Nothing sent. Inspect computer.actions(element).")
        }
      }
      effect = WindowEffect(target)
      try checkElement(element, in: target)
      if let enabled = try axAttribute(element, kAXEnabledAttribute),
        CFGetTypeID(enabled) != CFBooleanGetTypeID() || (enabled as? Bool) != true
      {
        throw NativeError(
          "not_actionable",
          "The control is disabled. Nothing sent. Observe its state before continuing.")
      }

      var priorFocus: WindowFocus?
      if let selection {
        priorFocus = try WindowFocus(target)
        try selection.selection.checkValue(axAttribute(element, kAXValueAttribute) as? String)
      }
      let zoomWindow =
        action.name == "AXZoomWindow" ? try? axEnclosingWindow(element, pid: target.pid) : nil
      let priorSize = zoomWindow.flatMap { try? axBounds($0).size }
      try check()
      selectedText = selection
      try effect.accessibility(action.name, scope: target.window == nil ? "app" : "window") {
        if let field = action.attribute, let value {
          return AXUIElementSetAttributeValue(element, field as CFString, value)
        }
        let status = AXUIElementPerformAction(element, action.name as CFString)
        // Some providers resize the window and then report attributeUnsupported.
        // Check that exact window once. Never issue a second action.
        if status == .attributeUnsupported, let zoomWindow, let priorSize,
          (try? windows.checkOwner(target)) != nil, axHasPID(zoomWindow, target.pid),
          let current = try? axBounds(zoomWindow), current.size != priorSize
        {
          return .success
        }
        return status
      }
      if let selection {
        do {
          try checkElement(element, in: target)
          let focus = try WindowFocus(target)
          guard focus == priorFocus || focus.control == element else {
            throw NativeError("wrong_focus", "Keyboard focus changed during selection.")
          }
          try selection.checkReadback()
          selectedText?.confirmed = true
        } catch let error as NativeError {
          throw NativeError(
            error.code, "Selection sent but unverified. Do not type. \(error.message)",
            meta: error.meta)
        }
      }
      var result = effect.json(target)
      if action.attribute == kAXValueAttribute, let value {
        // A setter may succeed while the application rejects, normalizes or
        // defers the edit. Never export the value or retry a submitted write.
        let matches = try? valueMatches(value) {
          try checkElement(element, in: target)
          return try axAttribute(element, kAXValueAttribute)
        }
        result["valueMatches"] = matches as Any? ?? NSNull()
      }
      return ["effect": result]
    } catch let error as NativeError {
      effect.via = "accessibility"
      throw error.withEffect(effect.json(target))
    }
  }
}

func valueMatches(_ expected: CFTypeRef, read: () throws -> CFTypeRef?) rethrows -> Bool? {
  guard let actual = try read() else { return nil }
  return CFGetTypeID(actual) == CFGetTypeID(expected) && CFEqual(actual, expected)
}
