import AppKit
import Carbon.HIToolbox

// The names denote physical ANSI positions. Text uses a Unicode payload instead.
// Plus is the independent + key so down never has to synthesize a second key.
struct MacKey {
  let name: String
  let code: CGKeyCode
  let flag: CGEventFlags

  private init(_ name: String, _ code: Int, _ flag: CGEventFlags = []) {
    self.name = name
    self.code = CGKeyCode(code)
    self.flag = flag
  }

  static let modifiers = [
    MacKey("cmd", kVK_Command, .maskCommand), MacKey("ctrl", kVK_Control, .maskControl),
    MacKey("alt", kVK_Option, .maskAlternate), MacKey("shift", kVK_Shift, .maskShift),
    MacKey("fn", kVK_Function, .maskSecondaryFn),
  ]

  private static let tab = MacKey("Tab", kVK_Tab)
  private static let enter = MacKey("Enter", kVK_Return)
  // A Unicode packet doesn't press a physical key. AppKit preserves this
  // non-keyboard code and the CGEvent Unicode payload. Using virtual key 0
  // here would press (and later release) the user's ANSI A key.
  private static let unicodeCarrier = MacKey("Unicode", Int(CGKeyCode.max))
  var physicalCode: CGKeyCode? { code == Self.unicodeCarrier.code ? nil : code }

  static let keys: [MacKey] = {
    let letters = [
      kVK_ANSI_A, kVK_ANSI_B, kVK_ANSI_C, kVK_ANSI_D, kVK_ANSI_E, kVK_ANSI_F, kVK_ANSI_G,
      kVK_ANSI_H, kVK_ANSI_I, kVK_ANSI_J, kVK_ANSI_K, kVK_ANSI_L, kVK_ANSI_M, kVK_ANSI_N,
      kVK_ANSI_O, kVK_ANSI_P, kVK_ANSI_Q, kVK_ANSI_R, kVK_ANSI_S, kVK_ANSI_T, kVK_ANSI_U,
      kVK_ANSI_V, kVK_ANSI_W, kVK_ANSI_X, kVK_ANSI_Y, kVK_ANSI_Z,
    ]
    let numbers = [
      kVK_ANSI_0, kVK_ANSI_1, kVK_ANSI_2, kVK_ANSI_3, kVK_ANSI_4,
      kVK_ANSI_5, kVK_ANSI_6, kVK_ANSI_7, kVK_ANSI_8, kVK_ANSI_9,
    ]
    let keypad = [
      kVK_ANSI_Keypad0, kVK_ANSI_Keypad1, kVK_ANSI_Keypad2, kVK_ANSI_Keypad3, kVK_ANSI_Keypad4,
      kVK_ANSI_Keypad5, kVK_ANSI_Keypad6, kVK_ANSI_Keypad7, kVK_ANSI_Keypad8, kVK_ANSI_Keypad9,
    ]
    let functions = [
      kVK_F1, kVK_F2, kVK_F3, kVK_F4, kVK_F5, kVK_F6, kVK_F7, kVK_F8, kVK_F9, kVK_F10,
      kVK_F11, kVK_F12, kVK_F13, kVK_F14, kVK_F15, kVK_F16, kVK_F17, kVK_F18, kVK_F19, kVK_F20,
    ]
    var keys = zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", letters).map { MacKey(String($0), $1) }
    keys += numbers.enumerated().map { MacKey(String($0), $1) }
    keys += functions.enumerated().map { MacKey("F\($0 + 1)", $1) }
    keys += keypad.enumerated().map { MacKey("Numpad\($0)", $1) }
    keys += [
      enter, tab, MacKey("Space", kVK_Space),
      MacKey("Escape", kVK_Escape), MacKey("Backspace", kVK_Delete),
      MacKey("ForwardDelete", kVK_ForwardDelete), MacKey("Home", kVK_Home), MacKey("End", kVK_End),
      MacKey("PageUp", kVK_PageUp), MacKey("PageDown", kVK_PageDown),
      MacKey("ArrowLeft", kVK_LeftArrow), MacKey("ArrowRight", kVK_RightArrow),
      MacKey("ArrowUp", kVK_UpArrow), MacKey("ArrowDown", kVK_DownArrow),
      MacKey("Plus", kVK_ANSI_KeypadPlus), MacKey("Minus", kVK_ANSI_Minus),
      MacKey("NumpadEnter", kVK_ANSI_KeypadEnter), MacKey("NumpadSubtract", kVK_ANSI_KeypadMinus),
      MacKey("NumpadMultiply", kVK_ANSI_KeypadMultiply), MacKey("NumpadDivide", kVK_ANSI_KeypadDivide),
      MacKey("NumpadDecimal", kVK_ANSI_KeypadDecimal), MacKey("NumpadEqual", kVK_ANSI_KeypadEquals),
      MacKey("NumpadClear", kVK_ANSI_KeypadClear), MacKey("=", kVK_ANSI_Equal),
      MacKey("[", kVK_ANSI_LeftBracket), MacKey("]", kVK_ANSI_RightBracket),
      MacKey(";", kVK_ANSI_Semicolon), MacKey("'", kVK_ANSI_Quote), MacKey("\\", kVK_ANSI_Backslash),
      MacKey(",", kVK_ANSI_Comma), MacKey(".", kVK_ANSI_Period), MacKey("/", kVK_ANSI_Slash),
      MacKey("`", kVK_ANSI_Grave),
    ]
    return keys
  }()

  private static let lookup: [String: MacKey] = {
    var names = Dictionary(uniqueKeysWithValues: (keys + modifiers).map { ($0.name.lowercased(), $0) })
    names["primary"] = names["cmd"]
    names["return"] = enter
    return names
  }()

  static func parse(_ name: String) throws -> MacKey {
    guard name.unicodeScalars.allSatisfy({ $0.isASCII }),
      let key = lookup[name.lowercased()] else {
      throw NativeError("unsupported", "Unknown macOS key. Check computer.status({keys:true}).")
    }
    return key
  }

  static func parseModifiers(_ names: [String]) throws -> [MacKey] {
    var codes = Set<CGKeyCode>()
    return try names.map {
      let key = try parse($0)
      guard !key.flag.isEmpty, codes.insert(key.code).inserted else {
        throw NativeError("invalid_argument", "Use distinct modifiers. primary is cmd on macOS.")
      }
      return key
    }
  }

  static func chord(_ text: String) throws -> [MacKey] {
    let parts = text.components(separatedBy: "+")
    guard let last = parts.last, !parts.contains("") else { throw NativeError.invalid }
    let key = try parse(last)
    guard parts.count == 1 || key.flag.isEmpty else {
      throw NativeError("invalid_argument", "A chord needs one main key after the modifiers.")
    }
    return try parseModifiers(Array(parts.dropLast())) + [key]
  }

  // Command shortcuts can use a different layout than ordinary typing. Never
  // guess the keyboard position for a paste when the layout cannot confirm it.
  @MainActor static func pasteKey() throws -> MacKey {
    let unavailable = NativeError("unsupported", "The current macOS keyboard layout has no unique Command-V shortcut.")
    guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue(),
      let property = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData)
    else { throw unavailable }
    let data = Unmanaged<CFData>.fromOpaque(property).takeUnretainedValue()
    guard let bytes = CFDataGetBytePtr(data) else { throw unavailable }
    let layout = UnsafeRawPointer(bytes).assumingMemoryBound(to: UCKeyboardLayout.self)
    let type = UInt32(LMGetKbdType())
    let matches = withExtendedLifetime(source) {
      keys.filter { key in
        var dead: UInt32 = 0, count = 0
        var unit: UniChar = 0
        return UCKeyTranslate(layout, key.code, UInt16(kUCKeyActionDown), UInt32(cmdKey >> 8),
          type, UInt32(kUCKeyTranslateNoDeadKeysMask), &dead, 1, &count, &unit) == noErr
          && count == 1 && (unit == 0x76 || unit == 0x56)
      }
    }
    guard matches.count == 1, let match = matches.first else { throw unavailable }
    return match
  }

  // Swift iterates extended grapheme clusters, including CRLF as one newline.
  static func text(_ character: Character) -> (key: MacKey, units: [UniChar]) {
    switch character {
    case "\r", "\n", "\r\n": return (enter, [])
    case "\t": return (tab, [])
    default: return (unicodeCarrier, Array(character.utf16))
    }
  }

  static func carriers(_ text: String) -> [MacKey] {
    let bytes = text.utf8
    var keys: [MacKey] = []
    if bytes.contains(9) { keys.append(tab) }
    if bytes.contains(10) || bytes.contains(13) { keys.append(enter) }
    if bytes.contains(where: { $0 != 9 && $0 != 10 && $0 != 13 }) { keys.append(unicodeCarrier) }
    return keys
  }
}

struct KeyStroke {
  // The private Quartz state table lives as long as its source, including
  // when this stroke is held by a later Cell's release closure.
  private let source: CGEventSource
  let key: MacKey
  let down: CGEvent
  let up: CGEvent

  init(_ key: MacKey, source: CGEventSource, flags: CGEventFlags, units: [UniChar] = []) throws {
    guard let down = CGEvent(keyboardEventSource: source, virtualKey: key.code, keyDown: true),
      let up = CGEvent(keyboardEventSource: source, virtualKey: key.code, keyDown: false)
    else { throw NativeError("native_error", "Quartz could not prepare the keyboard events.") }
    down.flags = flags.union(key.flag)
    up.flags = flags
    if !units.isEmpty {
      for event in [down, up] {
        event.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
        var count = 0
        event.keyboardGetUnicodeString(maxStringLength: 0, actualStringLength: &count, unicodeString: nil)
        guard count == units.count else {
          throw NativeError("unsupported", "Quartz could not encode a complete Unicode character.")
        }
      }
    }
    self.source = source
    self.key = key
    self.down = down
    self.up = up
  }
}
