import AppKit
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

// Frame coordinates describe exactly the pixels frozen below. AppKit AX and
// WindowServer use global, top-left screen points. The image starts at (0, 0).
struct CapturePlan {
  let window: CGSize
  let region: CGRect
  let width: Int
  let height: Int
  let sourceWidth: Int
  let sourceHeight: Int

  init(bounds: CGRect, scale: CGFloat, options: JSON, root: CGRect?) throws {
    guard scale.isFinite, scale > 0, bounds.width > 0, bounds.height > 0,
      bounds.width.isFinite, bounds.height.isFinite
    else { throw NativeError.stale }
    window = bounds.size
    let full = CGRect(origin: .zero, size: window)
    if let root {
      guard options["crop"] == nil else { throw NativeError.invalid }
      region = root.intersection(bounds).offsetBy(dx: -bounds.minX, dy: -bounds.minY)
    } else if let value = options["crop"] {
      guard let crop = value as? JSON, let x = crop["x"] as? CGFloat, let y = crop["y"] as? CGFloat,
        let w = crop["width"] as? CGFloat, let h = crop["height"] as? CGFloat, w > 0, h > 0
      else { throw NativeError.invalid }
      region = CGRect(x: x, y: y, width: w, height: h)
    } else {
      region = full
    }
    guard !region.isNull, !region.isEmpty, full.contains(region) else {
      throw NativeError(
        "out_of_bounds", "The capture region must be inside the window (\(bounds.width) × \(bounds.height) points).")
    }

    var density = scale
    if let limit = options["maxWidth"] {
      guard let maximum = limit as? Int, maximum > 0 else { throw NativeError.invalid }
      density = min(density, CGFloat(maximum) / region.width)
    }
    if let limit = options["maxHeight"] {
      guard let maximum = limit as? Int, maximum > 0 else { throw NativeError.invalid }
      density = min(density, CGFloat(maximum) / region.height)
    }
    // Fit high-density windows into the existing per-Cell RGBA budget in
    // one capture. The delivered dimensions still own the pixel mapping.
    let pixelBudget = CGFloat(cellByteLimit / 4)
    let fits = density * region.width * (density * region.height) <= pixelBudget
    if !fits {
      density = (pixelBudget / region.width / region.height).squareRoot()
    }
    let rounding: FloatingPointRoundingRule = fits ? .toNearestOrAwayFromZero : .down
    guard let w = Int(exactly: (region.width * density).rounded(rounding)),
      let h = Int(exactly: (region.height * density).rounded(rounding))
    else { throw NativeError.exhausted }
    width = max(1, w)
    height = max(1, h)
    // This is the decoded RGBA buffer within Code Mode's per-cell budget.
    guard width <= cellByteLimit / 4 / height else { throw NativeError.exhausted }
    // ScreenCaptureKit can downsample a whole window directly. For local
    // crops keep native sampling until the one exact transform below.
    if region == full {
      sourceWidth = width
      sourceHeight = height
    } else {
      guard let sw = Int(exactly: (window.width * scale).rounded(.up)),
        let sh = Int(exactly: (window.height * scale).rounded(.up)), sw > 0, sh > 0
      else { throw NativeError.exhausted }
      sourceWidth = sw
      sourceHeight = sh
    }
  }

  func freeze(_ image: CGImage) throws -> Data {
    guard image.width == sourceWidth, image.height == sourceHeight else {
      throw NativeError("stale_observation", "The capture surface size changed. Observe the window again.")
    }
    guard let space = CGColorSpace(name: CGColorSpace.sRGB),
      let context = CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8,
        bytesPerRow: width * 4, space: space,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw NativeError.exhausted }
    // A bitmap context draws from the bottom left. Transform the entire
    // image and clip at the destination, retaining fractional crop edges.
    let sx = CGFloat(width) / region.width
    let sy = CGFloat(height) / region.height
    context.interpolationQuality = .high
    context.draw(
      image,
      in: CGRect(
        x: -region.minX * sx, y: (region.maxY - window.height) * sy,
        width: window.width * sx, height: window.height * sy))
    let bytes = NSMutableData()
    let png = UTType.png.identifier as CFString
    guard let bitmap = context.makeImage(),
      let encoder = CGImageDestinationCreateWithData(bytes, png, 1, nil)
    else { throw NativeError.exhausted }
    CGImageDestinationAddImage(encoder, bitmap, nil)
    guard CGImageDestinationFinalize(encoder),
      let source = CGImageSourceCreateWithData(bytes, nil),
      CGImageSourceGetType(source) == png, CGImageSourceGetCount(source) == 1,
      let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
      properties[kCGImagePropertyPixelWidth] as? Int == width,
      properties[kCGImagePropertyPixelHeight] as? Int == height
    else {
      throw NativeError("native_error", "The window could not be encoded as a verified PNG.")
    }
    guard bytes.length + ((bytes.length + 2) / 3) * 4 <= cellByteLimit else { throw NativeError.exhausted }
    return Data(referencing: bytes)
  }
}

// ScreenCaptureKit's async overlay can wait forever after a replayd
// disconnect. Its callback has no cancellation handle. A cancelled stream
// releases the serial command queue and drops any late system reply.
@MainActor func captureReply<T>(
  _ start: (@escaping @Sendable (T?, Error?) -> Void) -> Void
) async throws -> T {
  guard !Task.isCancelled else { throw NativeError.cancelled }
  let (stream, reply) = AsyncThrowingStream<T, Error>.makeStream()
  start { value, error in
    if let error { reply.finish(throwing: error) }
    else if let value {
      reply.yield(value)
      reply.finish()
    } else {
      reply.finish(throwing: NativeError("native_error", "ScreenCaptureKit returned an empty reply."))
    }
  }
  var iterator = stream.makeAsyncIterator()
  guard let value = try await iterator.next(), !Task.isCancelled else { throw NativeError.cancelled }
  return value
}

extension WindowStore {
  func capture(
    _ target: NativeTarget, options: JSON, root: CGRect?,
    check: () throws -> Void
  ) async throws -> JSON {
    func validate() throws {
      try check()
      guard CGPreflightScreenCaptureAccess() else {
        throw NativeError(
          "permission_required", "Allow screen recording for Pulsara before capturing the window.",
          meta: ["requiredGrant": "capture"])
      }
      try self.check(target)
    }
    try validate()
    guard let id = target.windowID, let bounds = target.bounds, !target.displays.isEmpty else {
      throw NativeError(
        "incomplete",
        "Cannot uniquely match this accessibility window to a capture surface. Check window positions and observe again."
      )
    }
    do {
      let catalog: SCShareableContent = try await captureReply { reply in
        SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly: false, completionHandler: reply)
      }
      try validate()
      let candidates = catalog.windows.filter { $0.windowID == id }
      guard candidates.count == 1, let window = candidates.first,
        window.owningApplication?.processID == target.pid, window.frame == bounds
      else {
        throw NativeError(
          "unavailable", "ScreenCaptureKit cannot confirm this window yet. Check the window and observe again.")
      }
      let filter = SCContentFilter(desktopIndependentWindow: window)
      guard filter.contentRect.size == bounds.size else { throw NativeError.stale }
      let plan = try CapturePlan(bounds: bounds, scale: CGFloat(filter.pointPixelScale), options: options, root: root)
      let config = SCStreamConfiguration()
      config.width = plan.sourceWidth
      config.height = plan.sourceHeight
      config.showsCursor = false
      config.colorSpaceName = CGColorSpace.sRGB
      config.includeChildWindows = false
      config.ignoreShadowsSingleWindow = true
      config.ignoreGlobalClipSingleWindow = true
      // Fill the rounded raster exactly, without edge letterboxing.
      config.preservesAspectRatio = false
      config.scalesToFit = false
      try validate()
      let image: CGImage = try await captureReply { reply in
        SCScreenshotManager.captureImage(contentFilter: filter, configuration: config, completionHandler: reply)
      }
      try validate()
      let encoded = try await Task.detached {
        try autoreleasepool { try plan.freeze(image).base64EncodedString() }
      }.value
      try validate()
      let frame: JSON = ["width": plan.width, "height": plan.height, "region": rectJSON(plan.region)]
      return ["frame": frame, "pngBase64": encoded]
    } catch let failure as NativeError {
      throw failure
    } catch {
      try validate()
      throw NativeError(
        "native_error", "ScreenCaptureKit failed: \(error.localizedDescription). Check the window and capture grant.")
    }
  }
}
