import AppKit
import ApplicationServices
import Security

// The parent verifies the helper and the app seal before spawning. In turn,
// accept only the main executable of the containing app or the development
// project's Electron runtime. No paths, process IDs or trust flags from stdin.
func validParent() -> Bool {
  let parent = getppid()
  guard parent > 1, getuid() == geteuid(),
    let executable = Bundle.main.executableURL?.resolvingSymlinksInPath()
  else { return false }
  let root = executable.deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent()
  let development = root.lastPathComponent != "Contents"
  let host =
    development
    ? root.appendingPathComponent("node_modules/electron/dist/Electron.app")
    : root.deletingLastPathComponent()
  let id = development ? "com.github.Electron" : "dev.pulsara.desktop"
  let flags = SecCSFlags()
  var code: SecCode?
  var requirement: SecRequirement?
  var descriptor: SecStaticCode?
  var path: CFURL?
  guard
    SecCodeCopyGuestWithAttributes(
      nil, [kSecGuestAttributePid: parent] as CFDictionary, flags, &code) == errSecSuccess,
    let code,
    SecRequirementCreateWithString("identifier \"\(id)\"" as CFString, flags, &requirement)
      == errSecSuccess,
    let requirement, SecCodeCheckValidity(code, flags, requirement) == errSecSuccess,
    SecCodeCopyStaticCode(code, flags, &descriptor) == errSecSuccess, let descriptor,
    SecCodeCopyPath(descriptor, flags, &path) == errSecSuccess, let path,
    (path as URL).resolvingSymlinksInPath().path == host.resolvingSymlinksInPath().path,
    getppid() == parent
  else { return false }
  return true
}

// Quartz checks the GUI login and console owner. Electron also checks the
// screen-lock state with powerMonitor and cancels on suspend or user switch.
@MainActor struct DesktopState {
  let locked: Bool?
  var interactive: Bool { locked == false }

  // A visible broker window says nothing about the requester or permission.
  // Do not inspect its AX tree, read its title or create a window identity.
  static func systemDialogVisible() -> Bool {
    let brokers = Set(NSWorkspace.shared.runningApplications.compactMap { app -> pid_t? in
      guard MacApplication.promptBroker(app.bundleIdentifier),
        app.executableURL?.path.hasPrefix("/System/Library/") == true
      else { return nil }
      return app.processIdentifier
    })
    guard !brokers.isEmpty,
      let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [JSON]
    else { return false }
    return rows.contains { isDialogSurface($0, brokers: brokers) }
  }

  static func isDialogSurface(_ row: JSON, brokers: Set<pid_t>) -> Bool {
    guard let pid = row[kCGWindowOwnerPID as String] as? pid_t, brokers.contains(pid),
      let alpha = row[kCGWindowAlpha as String] as? CGFloat, alpha > 0,
      let bounds = row[kCGWindowBounds as String] as? JSON,
      let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary)
    else { return false }
    return !rect.isEmpty && !rect.isInfinite
  }

  init() {
    guard let session = CGSessionCopyCurrentDictionary() as? JSON,
      let uid = session[kCGSessionUserIDKey as String] as? uid_t,
      let console = session[kCGSessionOnConsoleKey as String] as? Bool,
      let loggedIn = session[kCGSessionLoginDoneKey as String] as? Bool
    else {
      locked = nil
      return
    }
    guard uid == getuid(), console, loggedIn, CGDisplayIsAsleep(CGMainDisplayID()) == 0
    else {
      locked = true
      return
    }
    guard let active = NSWorkspace.shared.frontmostApplication else {
      locked = nil
      return
    }
    locked = active.bundleIdentifier == "com.apple.loginwindow"
  }

  func requireInteractive() throws {
    guard interactive else {
      throw NativeError(
        "locked", "Cannot verify an unlocked interactive desktop. Reselect the target after unlocking.")
    }
  }
}

// Only operations competing for a shared resource sample HID counters.
// A collision interrupts that operation. It never transfers desktop control.
struct SystemInputActivity {
  private static let keyboard: [CGEventType] = [.keyDown, .keyUp, .flagsChanged]
  private static let all: [CGEventType] = keyboard + [
    .mouseMoved, .scrollWheel, .leftMouseDown, .leftMouseUp, .leftMouseDragged,
    .rightMouseDown, .rightMouseUp, .rightMouseDragged,
    .otherMouseDown, .otherMouseUp, .otherMouseDragged,
  ]
  private let counts: [(CGEventType, UInt32)]

  init?(_ command: Command, count: (CGEventType) -> UInt32 = hardwareCount) {
    let events: [CGEventType]
    if command.method == "activate" || command.method == "show" {
      events = Self.keyboard
    } else if (command.data["options"] as? JSON)?["route"] as? String == "system" {
      events = Self.all
    } else {
      return nil
    }
    counts = events.map { ($0, count($0)) }
  }

  private static func hardwareCount(_ type: CGEventType) -> UInt32 {
    CGEventSource.counterForEventType(.hidSystemState, eventType: type)
  }

  func check(count: (CGEventType) -> UInt32 = hardwareCount) throws {
    if counts.contains(where: { count($0.0) != $0.1 }) {
      throw NativeError("interference", "Concurrent physical input. Check the target and any effects before continuing.")
    }
  }
}

@MainActor struct EffectSample {
  private let front = NSWorkspace.shared.frontmostApplication
  private let pointer = CGEvent(source: nil)?.location

  func complete(_ effect: JSON) -> JSON {
    var facts = effect
    let now = EffectSample()
    if facts["pointerMoved"] == nil || facts["pointerMoved"] is NSNull {
      if let pointer, let after = now.pointer {
        facts["pointerMoved"] = pointer != after
      } else {
        facts["pointerMoved"] = NSNull()
      }
    }
    if facts["foregroundChanged"] == nil || facts["foregroundChanged"] is NSNull {
      // Equal foreground applications do not prove the same window is front.
      if let front, let after = now.front, front != after {
        facts["foregroundChanged"] = true
      } else {
        facts["foregroundChanged"] = NSNull()
      }
    }
    return facts
  }
}
