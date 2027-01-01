import ApplicationServices
import Foundation

extension AXKind {
  func standardRole(parent: String? = nil) -> String {
    switch subrole {
    case "AXDialog", "AXSystemDialog", "AXApplicationDialog", "AXApplicationAlertDialog":
      return "dialog"
    case "AXSwitch": return "switch"
    case "AXOutlineRow", "AXTreeItem": return "treeItem"
    case "AXListItem": return "listItem"
    case "AXTabButton": return "tab"
    default: break
    }
    switch role {
    case "AXApplication": return "application"
    case "AXWindow", "AXDrawer": return "window"
    case "AXSheet", "AXDialog", "AXPopover": return "dialog"
    case "AXButton", "AXMenuButton", "AXDisclosureTriangle": return "button"
    case "AXLink": return "link"
    case "AXStaticText", "AXHeading": return "text"
    case "AXTextField", "AXSecureTextField", "AXSearchField", "AXDateField", "AXTimeField":
      return "textField"
    case "AXTextArea": return "textArea"
    case "AXCheckBox": return "checkBox"
    case "AXRadioButton": return parent == "tabGroup" ? "tab" : "radioButton"
    case "AXSwitch": return "switch"
    case "AXComboBox", "AXPopUpButton": return "comboBox"
    case "AXList": return "list"
    case "AXListItem": return "listItem"
    case "AXTable", "AXGrid": return "table"
    case "AXRow":
      if parent == "tree" { return "treeItem" }
      return parent == "list" ? "listItem" : "row"
    case "AXCell": return "cell"
    case "AXOutline", "AXTree": return "tree"
    case "AXTreeItem": return "treeItem"
    case "AXMenuBar": return "menuBar"
    case "AXMenu": return "menu"
    case "AXMenuBarItem", "AXMenuItem": return "menuItem"
    case "AXTab", "AXTabButton": return "tab"
    case "AXTabGroup": return "tabGroup"
    case "AXSlider": return "slider"
    case "AXScrollArea": return "scrollArea"
    case "AXToolbar": return "toolBar"
    case "AXGroup", "AXSplitGroup", "AXRadioGroup": return "group"
    case "AXImage": return "image"
    default: return "other"
    }
  }

  var hasText: Bool {
    ["textField", "textArea", "text", "comboBox"].contains(standardRole())
  }

  // AppKit's built-in window and scroll buttons have no text label. AX gives
  // their localized purpose via the specific subrole's spoken description.
  private var systemButton: Bool {
    guard role == kAXButtonRole, let subrole else { return false }
    return [
      kAXCloseButtonSubrole, kAXMinimizeButtonSubrole, kAXZoomButtonSubrole,
      kAXFullScreenButtonSubrole, kAXIncrementArrowSubrole, kAXDecrementArrowSubrole,
      kAXIncrementPageSubrole, kAXDecrementPageSubrole,
    ].contains(subrole)
  }

  // Check protection BEFORE asking AX for any content (including descendants).
  func attributes(details: Bool) -> [String] {
    var names = [kAXPositionAttribute, kAXSizeAttribute, kAXFocusedAttribute, kAXEnabledAttribute]
    guard !secure else { return names }
    names += [
      kAXTitleAttribute, kAXDescriptionAttribute, kAXTitleUIElementAttribute, kAXValueAttribute,
      kAXExpandedAttribute, kAXSelectedAttribute, kAXElementBusyAttribute, kAXARIASetSizeAttribute,
    ]
    if hasText {
      names += [
        kAXPlaceholderValueAttribute, kAXSelectedTextRangeAttribute, kAXSelectedTextAttribute,
        kAXIsEditableAttribute,
      ]
    }
    if isWindow { names.append(kAXMinimizedAttribute) }
    if standardRole() == "comboBox" { names.append(kAXSelectedChildrenAttribute) }
    if systemButton { names.append(kAXRoleDescriptionAttribute) }
    if role == kAXRowRole { names.append(kAXDisclosingAttribute) }
    if ["table", "tree", "list"].contains(standardRole()) {
      names += [kAXRowCountAttribute, kAXARIARowCountAttribute]
    }
    if details { names += [kAXIdentifierAttribute, kAXHelpAttribute, kAXURLAttribute] }
    return names
  }
}

struct AXNode {
  let kind: AXKind
  let values: [String: CFTypeRef]
  var failed: [String] = []

  // The SDK batch result is positional. A failed attribute can have a wrapped
  // AXError while its peers contain real data. Never serialize raw CF objects.
  static func read(_ element: AXUIElement, kind: AXKind, details: Bool) throws -> Self {
    let names = kind.attributes(details: details)
    var batch: CFArray?
    let status = AXUIElementCopyMultipleAttributeValues(element, names as CFArray, [], &batch)
    let results: [AnyObject]?
    switch status {
    case .success:
      guard let batch, CFArrayGetCount(batch) == names.count else {
        throw NativeError("incomplete", "AX returned an incomplete attribute list.")
      }
      results = batch as [AnyObject]
    case .attributeUnsupported, .notImplemented, .failure:
      results = nil
    default:
      throw NativeError("incomplete", "AX attributes unavailable (\(status.rawValue)).")
    }
    var fields: [String: CFTypeRef] = [:]
    var failed = [String]()
    func individual(_ name: String) throws {
      do {
        fields[name] = try axAttribute(element, name)
      } catch let error as NativeError where error.code == "native_error" {
        failed.append(name)
      }
    }
    for (index, name) in names.enumerated() {
      guard let raw = results?[index] else {
        try individual(name)
        continue
      }
      if CFGetTypeID(raw) == CFNullGetTypeID() { continue }
      if CFGetTypeID(raw) == AXValueGetTypeID(), AXValueGetType(raw as! AXValue) == .axError {
        var error = AXError.failure
        AXValueGetValue(raw as! AXValue, .axError, &error)
        switch error {
        case .attributeUnsupported, .noValue, .notImplemented: continue
        case .failure:
          // Some providers reject a batch entry but serve a single attribute.
          try individual(name)
          continue
        case .invalidUIElement, .apiDisabled: try individual(name)
        default: failed.append(name)
        }
        continue
      }
      fields[name] = raw
    }
    return Self(kind: kind, values: fields, failed: failed)
  }

  private func flag(_ key: String) -> Bool? {
    // AX batch reads can deliver a CFNumber for a declared boolean.
    guard let raw = values[key] as? NSNumber, raw.doubleValue == 0 || raw.doubleValue == 1
    else { return nil }
    return raw.boolValue
  }

  private var scalar: Any? {
    guard !kind.secure, let raw = values[kAXValueAttribute] else { return nil }
    if let s = raw as? String { return s }
    if let n = raw as? NSNumber, n.doubleValue.isFinite { return n }
    return nil
  }

  private func name() -> String? {
    guard !kind.secure else { return nil }
    for key in [kAXTitleAttribute, kAXDescriptionAttribute] {
      if let label = values[key] as? String, !label.isEmpty { return label }
    }
    if kind.standardRole() == "text", let text = scalar as? String { return text }
    return nil
  }

  // A title element is a second reference. Resolve it only for a same-window,
  // non-protected static label, never by following arbitrary AX references.
  func label(for element: AXUIElement, pid: pid_t) -> String? {
    if kind.secure || (kind.standardRole() != "comboBox" && name() != nil) { return nil }
    guard let label = axAsElement(values[kAXTitleUIElementAttribute]),
      axHasPID(label, pid),
      let owner = try? axEnclosingWindow(element, pid: pid),
      let other = try? axEnclosingWindow(label, pid: pid), CFEqual(owner, other),
      (try? axProtected(label)) == false, (try? AXKind(label).role) == kAXStaticTextRole
    else { return nil }
    return (try? axAttribute(label, kAXValueAttribute)) as? String
  }

  private func selection(_ row: inout JSON) {
    row["selection"] = NSNull()
    let selected = values[kAXSelectedTextAttribute] as? String
    guard let range = SemanticValue.rangeValue(values[kAXSelectedTextRangeAttribute]) else {
      row["selectedText"] = selected
      return
    }
    if let value = scalar as? String {
      guard SemanticSelection.valid(range, in: value) else { return }
      if let selected,
        !(value as NSString).substring(with: range).utf16.elementsEqual(selected.utf16)
      {
        return
      }
    } else if let selected, selected.utf16.count != range.length {
      return
    }
    row["selection"] = ["location": range.location, "length": range.length]
    row["selectedText"] = selected
  }

  func project(
    index: Int, parent: Int?, parentRole: String?, window: JSON?, frame: CGRect?,
    focused: Bool?, visible: Bool?, details: Bool, label: String? = nil,
    valueWritable: Bool? = nil, selectionWritable: Bool? = nil,
    selectedByParent: Bool = false
  ) -> JSON {
    let role = kind.standardRole(parent: parentRole)
    var state: JSON = ["secure": kind.secure]
    state["focused"] = focused ?? flag(kAXFocusedAttribute)
    state["enabled"] = flag(kAXEnabledAttribute)
    state["visible"] = flag(kAXMinimizedAttribute) == true ? false : visible
    var row: JSON = [
      "index": index, "parent": parent as Any? ?? NSNull(), "role": role,
      "window": window as Any? ?? NSNull(), "name": NSNull(), "bounds": NSNull(),
    ]
    if let bounds = try? axBounds(
      position: values[kAXPositionAttribute], size: values[kAXSizeAttribute])
    {
      if let frame, window != nil {
        row["bounds"] = rectJSON(bounds.offsetBy(dx: -frame.origin.x, dy: -frame.origin.y))
      }
      if details {
        row["nativeBounds"] = rectJSON(bounds)
        row["nativeUnit"] = "point"
      }
    }
    if details {
      row["nativeRole"] = kind.role
      row["subrole"] = kind.subrole
    }
    if !kind.secure {
      // A popup's title may describe an option rather than the associated label.
      let comboLabel = role == "comboBox" && label?.isEmpty == false ? label : nil
      if let label = comboLabel ?? name() ?? label ?? (values[kAXRoleDescriptionAttribute] as? String)
        ?? values[kAXTitleAttribute] as? String
      {
        row["name"] = label
      }
      // A failed higher-priority attribute can change the accessible name.
      if comboLabel == nil && (failed.contains(kAXTitleAttribute)
        || (failed.contains(kAXDescriptionAttribute) && (values[kAXTitleAttribute] as? String ?? "").isEmpty))
      { row["name"] = NSNull() }
      row["value"] = scalar
      let selected = flag(kAXSelectedAttribute)
      state["selected"] = selectedByParent ? (selected == false ? nil : true) : selected
      state["expanded"] = flag(kAXExpandedAttribute) ?? flag(kAXDisclosingAttribute)
      state["busy"] = flag(kAXElementBusyAttribute)
      if ["checkBox", "radioButton", "switch", "tab"].contains(role),
        let n = scalar as? NSNumber, n.doubleValue == 0 || n.doubleValue == 1
      {
        state[role == "tab" ? "selected" : "checked"] = n.boolValue
      }
      if kind.hasText {
        state["editable"] = flag(kAXIsEditableAttribute) ?? valueWritable
        row["placeholder"] = values[kAXPlaceholderValueAttribute] as? String
        row["selectionWritable"] = selectionWritable
        selection(&row)
      }
      if details {
        row["identifier"] = values[kAXIdentifierAttribute] as? String
        row["description"] = values[kAXDescriptionAttribute] as? String
        row["help"] = values[kAXHelpAttribute] as? String
        if let raw = values[kAXURLAttribute] {
          row["url"] = (raw as? URL)?.absoluteString ?? raw as? String
        }
      }
    }
    row["state"] = state
    return row
  }
}
