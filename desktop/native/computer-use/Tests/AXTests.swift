import ApplicationServices
import Foundation

@MainActor func testAX() throws {
  for (native, expected) in [
    "AXApplication": "application", "AXWindow": "window", "AXSheet": "dialog",
    "AXButton": "button", "AXLink": "link", "AXStaticText": "text",
    "AXTextField": "textField", "AXTextArea": "textArea", "AXCheckBox": "checkBox",
    "AXRadioButton": "radioButton", "AXSwitch": "switch", "AXComboBox": "comboBox",
    "AXList": "list", "AXListItem": "listItem", "AXTable": "table", "AXCell": "cell",
    "AXRow": "row", "AXOutline": "tree", "AXTreeItem": "treeItem", "AXMenuBar": "menuBar",
    "AXMenu": "menu", "AXMenuBarItem": "menuItem", "AXMenuItem": "menuItem", "AXTab": "tab",
    "AXTabGroup": "tabGroup", "AXSlider": "slider", "AXScrollArea": "scrollArea",
    "AXToolbar": "toolBar", "AXGroup": "group", "AXImage": "image", "AXCustom": "other",
  ] {
    precondition(AXKind(role: native).standardRole() == expected)
  }
  precondition(AXKind(role: "AXWindow", subrole: "AXSystemDialog").standardRole() == "dialog")
  precondition(AXKind(role: "AXCheckBox", subrole: "AXSwitch").standardRole() == "switch")
  precondition(AXKind(role: "AXRadioButton").standardRole(parent: "tabGroup") == "tab")
  precondition(AXKind(role: "AXRow", subrole: "AXOutlineRow").standardRole() == "treeItem")
  for boundary in ["AXWindow", "AXPopover", "AXSheet", "AXDrawer"] {
    precondition(AXKind(role: boundary).isWindow)
  }

  let field = AXKind(role: "AXTextField")
  let exact = "会👩‍🚀e\u{301}"
  let selection = NSRange(location: 1, length: "👩‍🚀".utf16.count)
  var point = CGPoint(x: -183.25, y: 80)
  var size = CGSize(width: 99, height: 21)
  var fields: [String: CFTypeRef] = [
    kAXPositionAttribute: AXValueCreate(.cgPoint, &point)!,
    kAXSizeAttribute: AXValueCreate(.cgSize, &size)!,
    kAXValueAttribute: exact as CFString,
    kAXSelectedTextRangeAttribute: try SemanticValue.encodedRange(selection),
    kAXSelectedTextAttribute: "👩‍🚀" as CFString,
    kAXEnabledAttribute: NSNumber(value: 1),
    kAXFocusedAttribute: kCFBooleanFalse,
    kAXPlaceholderValueAttribute: "Enter" as CFString,
    kAXTitleAttribute: "" as CFString,
    kAXDescriptionAttribute: "Title" as CFString,
    kAXIdentifierAttribute: "entry" as CFString,
    kAXHelpAttribute: "Help" as CFString,
    kAXURLAttribute: URL(string: "https://example.org/")! as NSURL,
  ]

  func project(
    _ kind: AXKind, _ attributes: [String: CFTypeRef],
    details: Bool = true, window: JSON? = ["index": 1]
  ) -> JSON {
    let node = AXNode(kind: kind, values: attributes)
    let row = node.project(
      index: 2, parent: 1, parentRole: "window", window: window,
      frame: CGRect(x: -200, y: 50, width: 640, height: 480), focused: true, visible: nil,
      details: details, valueWritable: true, selectionWritable: false)
    precondition(JSONSerialization.isValidJSONObject(row))
    return row
  }
  let basic = project(field, fields, details: false)
  var focus: JSON = ["nodes": [basic, basic], "focusedIndex": 2, "focusedWindow": ["index": 1]]
  clearObservationFocus(&focus)
  precondition(focus["focusedIndex"] is NSNull && focus["focusedWindow"] is NSNull)
  let retained = focus["nodes"] as! [JSON]
  precondition(retained.count == 2)
  for row in retained {
    let state = row["state"] as! JSON
    precondition(state["focused"] == nil && state["enabled"] as? Bool == true)
    precondition(row["value"] as? String == exact)
  }
  precondition(basic["index"] as? Int == 2 && basic["parent"] as? Int == 1)
  precondition(basic["name"] as? String == "Title" && basic["value"] as? String == exact)
  precondition(basic["placeholder"] as? String == "Enter")
  precondition(basic["identifier"] == nil && basic["nativeBounds"] == nil)
  precondition(basic["selectedText"] as? String == "👩‍🚀")
  precondition(basic["selectionWritable"] as? Bool == false)
  precondition(basic["selection"] as? [String: Int] == ["location": 1, "length": selection.length])
  let state = basic["state"] as! JSON
  precondition(state["focused"] as? Bool == true && state["enabled"] as? Bool == true)
  precondition(state["editable"] as? Bool == true && state["secure"] as? Bool == false)
  precondition(state["visible"] == nil && state["selected"] == nil)
  let local = basic["bounds"] as! JSON
  precondition(local["x"] as? CGFloat == 16.75 && local["y"] as? CGFloat == 30)
  let details = project(field, fields, window: nil)
  precondition(details["bounds"] is NSNull && details["window"] is NSNull)
  precondition(details["identifier"] as? String == "entry")
  precondition(details["help"] as? String == "Help")
  precondition(details["nativeUnit"] as? String == "point")
  precondition((details["nativeBounds"] as? JSON)?["x"] as? CGFloat == point.x)
  precondition(details["url"] as? String == "https://example.org/")

  let password = AXKind(role: "AXTextField", subrole: kAXSecureTextFieldSubrole)
  precondition(
    Set(password.attributes(details: true))
      == Set([
        kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute, kAXFocusedAttribute,
      ]))
  // No content or indirect metadata even if a provider supplies extra fields.
  let protected = project(password, fields)
  precondition((protected["state"] as! JSON)["secure"] as? Bool == true)
  precondition(protected["name"] is NSNull)
  for key in [
    "value", "selection", "selectionWritable", "selectedText", "placeholder",
    "identifier", "help", "description", "url",
  ] { precondition(protected[key] == nil) }

  fields[kAXSelectedTextRangeAttribute] = try SemanticValue.encodedRange(
    NSRange(location: 2, length: 1))
  let invalid = project(field, fields)
  precondition(invalid["selection"] is NSNull && invalid["selectedText"] == nil)
  fields[kAXValueAttribute] = "" as CFString
  fields[kAXSelectedTextAttribute] = "" as CFString
  fields[kAXSelectedTextRangeAttribute] = try SemanticValue.encodedRange(
    NSRange(location: 0, length: 0))
  let empty = project(field, fields)
  precondition(empty["value"] as? String == "" && empty["selectedText"] as? String == "")
  precondition(empty["selection"] as? [String: Int] == ["location": 0, "length": 0])
  let opaque = project(AXKind(role: "CustomRole"), [:])
  precondition(opaque["name"] is NSNull && opaque["value"] == nil)
  precondition(
    opaque["role"] as? String == "other" && opaque["nativeRole"] as? String == "CustomRole")
  let close = AXKind(role: kAXButtonRole, subrole: kAXCloseButtonSubrole)
  precondition(close.attributes(details: false).contains(kAXRoleDescriptionAttribute))
  precondition(
    !AXKind(role: kAXButtonRole).attributes(details: true).contains(kAXRoleDescriptionAttribute))
  let named = project(close, [kAXRoleDescriptionAttribute: "关闭按钮" as CFString])
  precondition(named["name"] as? String == "关闭按钮")
  for role in [kAXPopUpButtonRole, kAXComboBoxRole] {
    let combo = AXKind(role: role)
    let title = [kAXTitleAttribute: "Previous" as CFTypeRef]
    let unknown = project(combo, title)
    precondition(unknown["name"] as? String == "Previous" && unknown["value"] == nil)
    let field = AXNode(kind: combo, values: [
      kAXTitleAttribute: "Previous" as CFString, kAXValueAttribute: "Edited" as CFString,
    ]).project(index: 1, parent: nil, parentRole: nil, window: nil, frame: nil,
      focused: nil, visible: nil, details: false, label: "Format")
    precondition(field["name"] as? String == "Format" && field["value"] as? String == "Edited")
    precondition((field["state"] as! JSON)["selected"] == nil)
  }
  for local in [nil, true, false] as [Bool?] {
    let child = AXNode(kind: AXKind(role: kAXStaticTextRole),
      values: local.map { [kAXSelectedAttribute: NSNumber(value: $0)] } ?? [:])
    let item = child.project(index: 2, parent: 1, parentRole: "comboBox", window: nil,
      frame: nil, focused: nil, visible: true, details: false, selectedByParent: true)
    let selection = (item["state"] as! JSON)["selected"] as? Bool
    precondition(selection == (local == false ? nil : true))
  }
  for value in [0, 1, 2] {
    let toggle = project(AXKind(role: "AXCheckBox"), [kAXValueAttribute: NSNumber(value: value)])
    let checked = (toggle["state"] as! JSON)["checked"] as? Bool
    precondition(checked == (value == 2 ? nil : value == 1))
    precondition(CFGetTypeID(toggle["value"] as! NSNumber) == CFNumberGetTypeID())
  }
}
