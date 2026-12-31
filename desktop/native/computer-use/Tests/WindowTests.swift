import AppKit
import ImageIO

private func expectWindowFailure(_ code: String, _ operation: () throws -> Void) {
  do {
    try operation()
    preconditionFailure("Expected \(code)")
  } catch let failure as NativeError {
    precondition(failure.code == code, failure.message)
  } catch { preconditionFailure("Unexpected error \(error)") }
}

// No launch, enumeration of the user's apps, input, permissions or screen capture.
@MainActor func testWindows() async throws {
  // Only a visible surface owned by a system broker can provide this hint.
  var dialog: JSON = [
    kCGWindowOwnerPID as String: pid_t(42), kCGWindowAlpha as String: CGFloat(1),
    kCGWindowBounds as String: CGRect(x: -200, y: 0, width: 170, height: 110).dictionaryRepresentation,
  ]
  precondition(MacApplication.promptBroker("com.apple.UserNotificationCenter"))
  precondition(!MacApplication.promptBroker("com.apple.systempreferences"))
  precondition(DesktopState.isDialogSurface(dialog, brokers: [42]))
  precondition(!DesktopState.isDialogSurface(dialog, brokers: [10]))
  dialog[kCGWindowAlpha as String] = CGFloat(0)
  precondition(!DesktopState.isDialogSurface(dialog, brokers: [42]))
  // A disconnected capture service may never call back. Cancellation must
  // allow the next command to finish without waiting for that old reply.
  var late: (@Sendable (Int?, Error?) -> Void)?
  let pending = Task { @MainActor in
    try await captureReply { late = $0 }
  }
  while late == nil { await Task.yield() }
  pending.cancel()
  do {
    _ = try await pending.value
    preconditionFailure("A cancelled capture published a result")
  } catch let issue as NativeError { precondition(issue.code == "cancelled") }
  let next: Int = try await captureReply { reply in
    late?(1, nil)
    reply(2, nil)
  }
  precondition(next == 2)

  let files = FileManager.default
  let scratch = try files.url(
    for: .itemReplacementDirectory, in: .userDomainMask,
    appropriateFor: files.temporaryDirectory, create: true)
  defer { try? files.removeItem(at: scratch) }
  let app = scratch.appendingPathComponent("Pulsara Fixture.app")
  let contents = app.appendingPathComponent("Contents")
  let executable = contents.appendingPathComponent("MacOS/Fixture")
  try files.createDirectory(at: executable.deletingLastPathComponent(), withIntermediateDirectories: true)
  let info = [
    "CFBundlePackageType": "APPL", "CFBundleExecutable": "Fixture", "CFBundleIdentifier": "dev.pulsara.fixture",
  ]
  try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
    .write(to: contents.appendingPathComponent("Info.plist"))
  func installExecutable() throws {
    // An inert file is sufficient for exercising Launch Services bundle resolution.
    try Data([0]).write(to: executable, options: .atomic)
    try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
  }
  try installExecutable()
  let installation = MacApplication.installed(app)!
  precondition(
    installation.matches("fixture") && installation.matches("DEV.PULSARA") && installation.matches("")
      && !installation.matches("Pul.*"))
  let checked = try MacApplication.forLaunch(installation.json)
  precondition(checked == installation)
  let alias = scratch.appendingPathComponent("Shortcut.app")
  try files.createSymbolicLink(at: alias, withDestinationURL: app)
  let resolved = MacApplication.installed(alias)
  precondition(resolved == installation && installation.matches(alias.path, resolvedPath: resolved?.path))
  precondition(MacApplication.installed(executable) == nil)
  precondition(MacApplication.protected("dev.pulsara.desktop") && MacApplication.protected("com.apple.SecurityAgent"))
  try installExecutable()
  expectWindowFailure("stale_target") { _ = try MacApplication.forLaunch(installation.json) }

  let frame = CGRect(x: -710, y: -30, width: 400, height: 200)
  var show = WindowEffect(nil)
  let selected: JSON = ["index": 1]
  var submitted = 0
  try show.submit("unhide", scope: "app") { submitted += 1; return true }
  let missing = try show.showResult(window: selected) {
    WindowList(rows: [["ref": ["index": 2], "visible": true]], issues: ["Unreadable window"])
  }
  precondition(missing["restored"] is NSNull && missing["window"] == nil)
  let unreadable = try show.showResult(window: selected) { throw NativeError("native_error", "Busy") }
  precondition(unreadable["restored"] is NSNull && show.dispatch == "sent" && submitted == 1)
  expectWindowFailure("stale_target") {
    _ = try show.showResult(window: selected) { WindowList(rows: [], issues: []) }
  }
  expectWindowFailure("permission_required") {
    _ = try show.showResult(window: selected) { throw NativeError("permission_required", "Denied") }
  }
  let a = WindowSurface(id: 380, bounds: frame, title: "Draft", visible: true, layer: 0)
  let b = WindowSurface(id: 381, bounds: frame, title: "Draft", visible: false, layer: 0)
  let c = WindowSurface(id: 382, bounds: frame.offsetBy(dx: 10, dy: 0), title: "Draft", visible: true, layer: 0)
  let draft = (frame, "Draft")
  let other = WindowSurface(id: 383, bounds: frame, title: "Archive", visible: true, layer: 0)
  let peers = [draft, (frame, "Archive")]
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [other, a], peers: peers)?.id == a.id)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [a, b], peers: peers) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [a, b], peers: [draft, draft]) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [other, a], peers: [draft, (frame, nil)]) == nil)
  precondition(
    WindowSurface.unique(bounds: frame, title: "Draft", among: [c, a], peers: [draft, (c.bounds, c.title)])?.id == a.id)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [a, b], peers: [draft]) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [a], peers: [draft, draft]) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [a], peers: [draft, (nil, nil)]) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Different", among: [a], peers: [draft]) == nil)
  precondition(WindowSurface.unique(bounds: frame, title: "Draft", among: [c], peers: [draft]) == nil)

  let scaled = try CapturePlan(bounds: frame, scale: 2, options: ["maxWidth": 600, "maxHeight": 100], root: nil)
  precondition(scaled.width == 200 && scaled.height == 100 && scaled.region.origin == .zero)
  let original = try CapturePlan(bounds: frame, scale: 2, options: ["maxWidth": 1000], root: nil)
  precondition(original.width == 800 && original.height == 400)
  let large = CGRect(x: 0, y: 0, width: 2560, height: 1440)
  let fit = try CapturePlan(bounds: large, scale: 2, options: [:], root: nil)
  precondition(fit.region == large && fit.width * fit.height * 4 <= cellByteLimit)
  precondition(fit.width > 2560 && abs(fit.height * 16 / 9 - fit.width) <= 2)
  precondition(fit.sourceWidth == fit.width && fit.sourceHeight == fit.height)
  let root = CGRect(x: -720, y: -20, width: 140, height: 200)
  let clipped = try CapturePlan(bounds: frame, scale: 2, options: [:], root: root)
  precondition(clipped.region == CGRect(x: 0, y: 10, width: 130, height: 190))
  precondition(clipped.width == 260 && clipped.height == 380)
  expectWindowFailure("out_of_bounds") {
    _ = try CapturePlan(bounds: frame, scale: 1, options: [:], root: frame.offsetBy(dx: frame.width, dy: 100))
  }
  expectWindowFailure("out_of_bounds") {
    _ = try CapturePlan(
      bounds: frame, scale: 1, options: ["crop": rectJSON(CGRect(x: 399.5, y: 0, width: 1, height: 1))], root: nil)
  }
  expectWindowFailure("resource_exhausted") {
    let huge = CGRect(x: 0, y: 0, width: cellByteLimit, height: 1)
    _ = try CapturePlan(bounds: huge, scale: 1, options: [:], root: nil)
  }

  // Synthetic non-symmetric quadrants expose a mistaken native Y flip and
  // show whether the independent crop and Retina scaling reach the PNG.
  let space = CGColorSpace(name: CGColorSpace.sRGB)!
  let pixels = CGContext(
    data: nil, width: 800, height: 400, bitsPerComponent: 8,
    bytesPerRow: 3200, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
  pixels.setFillColor(red: 0, green: 0, blue: 1, alpha: 1)
  pixels.fill(CGRect(x: 0, y: 0, width: 800, height: 400))
  pixels.setFillColor(red: 1, green: 0, blue: 0, alpha: 1)
  pixels.fill(CGRect(x: 200, y: 200, width: 600, height: 200))
  let region = CGRect(x: 140.5, y: 12.5, width: 100, height: 40)
  let crop = try CapturePlan(
    bounds: frame, scale: 2, options: ["crop": rectJSON(region), "maxHeight": 20], root: nil)
  precondition(crop.width == 50 && crop.height == 20 && crop.region == region)
  let png = try crop.freeze(pixels.makeImage()!)
  let source = CGImageSourceCreateWithData(png as CFData, nil)!
  let frozen = CGImageSourceCreateImageAtIndex(source, 0, nil)!
  precondition(frozen.width == crop.width && frozen.height == crop.height)
  let color = NSBitmapImageRep(cgImage: frozen).colorAt(x: 25, y: 10)!.usingColorSpace(.sRGB)!
  precondition(color.redComponent > 0.99 && color.blueComponent < 0.01)
  expectWindowFailure("stale_observation") { _ = try crop.freeze(frozen) }
}
