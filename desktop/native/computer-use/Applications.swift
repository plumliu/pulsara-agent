import AppKit
import Darwin

// Foundation shortens /private/var to /var. Preserve the filesystem spelling
// used by the other host-side realpath callers for identity checks.
private func canonicalPath(_ path: String) -> String? {
  guard path.hasPrefix("/"), !path.utf8.contains(0), let resolved = realpath(path, nil) else { return nil }
  defer { free(resolved) }
  return String(validatingUTF8: resolved)
}

// AppKit owns the running-app catalog and Launch Services owns bundle resolution.
// Neither a bundle identifier nor a path denotes the particular installation
// returned by discovery. Keep both filesystem objects and check them again on use.
private struct FileObject: Hashable {
  let device: String
  let inode: String

  init?(_ path: String) {
    var info = stat()
    guard stat(path, &info) == 0 else { return nil }
    device = String(info.st_dev)
    inode = String(info.st_ino)
  }
}

struct MacApplication: Hashable {
  let path: String
  let name: String
  let platformId: String?
  let executablePath: String
  private let source: FileObject
  private let binary: FileObject

  var json: JSON {
    [
      "path": path, "name": name, "platformId": platformId as Any? ?? NSNull(),
      "dev": source.device, "ino": source.inode, "executablePath": executablePath,
      "executableDev": binary.device, "executableIno": binary.inode,
    ]
  }

  static func promptBroker(_ bundle: String?) -> Bool {
    switch bundle?.lowercased() {
    case "com.apple.securityagent", "com.apple.securityuiagent",
      "com.apple.coreauthui", "com.apple.localauthentication.uiagent",
      "com.apple.tcc", "com.apple.tccd", "com.apple.usernotificationcenter",
      "com.apple.authorizationhost":
      return true
    default:
      return false
    }
  }

  // Never make the takeover controls or OS permission brokers targets.
  static func protected(_ bundle: String?) -> Bool {
    switch bundle?.lowercased() {
    case "dev.pulsara.desktop", "com.github.electron", "com.apple.systempreferences",
      "com.apple.systemsettings", "com.apple.loginwindow", "com.apple.notificationcenterui",
      "com.apple.controlcenter":
      return true
    default:
      return promptBroker(bundle)
    }
  }

  private static let hostPath = NSRunningApplication(processIdentifier: getppid())?
    .bundleURL.flatMap { canonicalPath($0.path) }

  private init?(path: String, name: String, platformId: String?, executable: String) {
    guard !Self.protected(platformId), !name.isEmpty,
      Self.hostPath.map({ path != $0 && !path.hasPrefix($0 + "/") }) ?? true,
      let source = FileObject(path), let binary = FileObject(executable)
    else { return nil }
    self.path = path
    self.name = name
    self.platformId = platformId
    self.executablePath = executable
    self.source = source
    self.binary = binary
  }

  static func installed(_ url: URL) -> Self? {
    guard url.isFileURL, let path = canonicalPath(url.path) else { return nil }
    let location = URL(fileURLWithPath: path)
    guard location.pathExtension.lowercased() == "app",
      let info = CFBundleCopyInfoDictionaryInDirectory(location as CFURL) as? JSON,
      (info["CFBundlePackageType"] as? String ?? "APPL") == "APPL",
      let executableName = info["CFBundleExecutable"] as? String,
      let bundle = CFBundleCreate(nil, location as CFURL),
      let executable = CFBundleCopyExecutableURL(bundle) as URL?,
      executable.lastPathComponent == executableName,
      let binary = canonicalPath(executable.path), binary.hasPrefix(path + "/"),
      FileManager.default.isExecutableFile(atPath: binary)
    else { return nil }
    var name =
      (try? location.resourceValues(forKeys: [.localizedNameKey]).localizedName)
      ?? info["CFBundleDisplayName"] as? String ?? info["CFBundleName"] as? String
      ?? location.deletingPathExtension().lastPathComponent
    if name.lowercased().hasSuffix(".app") { name.removeLast(4) }
    return Self(
      path: path, name: name, platformId: info["CFBundleIdentifier"] as? String,
      executable: binary)
  }

  static func running(_ app: NSRunningApplication) -> Self? {
    guard app.processIdentifier > 0, app.processIdentifier != getpid(),
      app.processIdentifier != getppid(), !app.isTerminated,
      !protected(app.bundleIdentifier), let executable = app.executableURL,
      let binary = canonicalPath(executable.path)
    else { return nil }
    if let bundle = app.bundleURL, bundle.pathExtension.lowercased() == "app" {
      guard let installation = installed(bundle), installation.executablePath == binary,
        app.bundleIdentifier == installation.platformId
      else { return nil }
      return installation
    }
    // Running unbundled GUI apps can be selected. Never offer an executable
    // path to Launch Services as if it were an application bundle.
    return Self(
      path: binary, name: app.localizedName ?? executable.lastPathComponent,
      platformId: app.bundleIdentifier, executable: binary)
  }

  func matches(_ query: String, resolvedPath: String? = nil) -> Bool {
    query.isEmpty || path == resolvedPath
      || [name, path, platformId ?? ""].contains {
        $0.range(of: query, options: [.literal, .caseInsensitive]) != nil
      }
  }

  static func forLaunch(_ identity: JSON) throws -> Self {
    guard let path = identity["path"] as? String, path.hasPrefix("/"), !path.utf8.contains(0),
      let current = installed(URL(fileURLWithPath: path)),
      (identity as NSDictionary).isEqual(to: current.json)
    else {
      throw NativeError(
        "stale_target",
        "Cannot verify the selected .app bundle and executable. Rediscover the installation with apps().")
    }
    return current
  }
}

struct MacInstance {
  let app: MacApplication
  let pid: pid_t
  let seconds: UInt64
  let micros: UInt64

  var json: JSON {
    ["app": app.json, "pid": pid, "startSeconds": seconds, "startMicros": micros]
  }

  init?(_ running: NSRunningApplication) {
    let pid = running.processIdentifier
    var info = proc_bsdinfo()
    let size = Int32(MemoryLayout.size(ofValue: info))
    guard pid > 0, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size,
      let app = MacApplication.running(running)
    else { return nil }
    // sys/proc_info.h defines PROC_PIDPATHINFO_MAXSIZE as 4 * MAXPATHLEN.
    var path = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
    guard proc_pidpath(pid, &path, UInt32(path.count)) > 0,
      canonicalPath(String(cString: path)) == app.executablePath,
      running.processIdentifier == pid, !running.isTerminated
    else { return nil }
    self.app = app
    self.pid = pid
    seconds = info.pbi_start_tvsec
    micros = info.pbi_start_tvusec
  }

  static func resolve(_ identity: JSON) throws -> NSRunningApplication {
    guard let pid = identity["pid"] as? pid_t, pid > 0,
      let app = NSRunningApplication(processIdentifier: pid), let current = Self(app),
      (identity as NSDictionary).isEqual(to: current.json)
    else {
      throw NativeError(
        "stale_target",
        "The application instance or its installation changed. Rediscover and select the intended instance.")
    }
    return app
  }
}

private struct InstallationScan {
  var installations: Set<MacApplication> = []
  var issues: [String] = []

  // Disk access is independent of the AppKit event loop. Searching a bundle
  // identifier includes all Launch Services matches, never its default alone.
  init(query: String, resolvedPath: String?, registered: [URL]) throws {
    let manager = FileManager.default
    var urls = registered
    if let resolvedPath, resolvedPath.lowercased().hasSuffix(".app") {
      urls.append(URL(fileURLWithPath: resolvedPath))
    }
    for url in urls {
      if let app = MacApplication.installed(url), app.matches(query, resolvedPath: resolvedPath) {
        installations.insert(app)
      }
    }
    let roots = manager.urls(for: .applicationDirectory, in: [.localDomainMask, .systemDomainMask, .userDomainMask])
    for root in roots where manager.fileExists(atPath: root.path) {
      var incomplete = false
      guard
        let iterator = manager.enumerator(
          at: root, includingPropertiesForKeys: [.isDirectoryKey],
          options: [.skipsHiddenFiles, .skipsPackageDescendants],
          errorHandler: { _, _ in
            incomplete = true
            return true
          }
        )
      else {
        issues.append("Cannot enumerate \(root.path).")
        continue
      }
      for case let url as URL in iterator {
        try Task.checkCancellation()
        guard url.pathExtension.lowercased() == "app" else { continue }
        iterator.skipDescendants()
        if let app = MacApplication.installed(url), app.matches(query) { installations.insert(app) }
      }
      if incomplete { issues.append("Some locations under \(root.path) could not be read.") }
    }
  }
}

extension WindowStore {
  func applications(_ options: JSON, check: () throws -> Void) async throws -> JSON {
    let query = options["query"] as? String
    let running = (options["running"] as? Bool) ?? (query == nil ? true : nil)
    let match = query ?? ""
    let resolvedPath = match.hasPrefix("/") ? await Task.detached { canonicalPath(match) }.value : nil
    try check()
    var catalog: [MacApplication: [JSON]] = [:]
    var issues: [String] = []
    if running != true {
      let registered =
        match.isEmpty || match.hasPrefix("/")
        ? [] : NSWorkspace.shared.urlsForApplications(withBundleIdentifier: match)
      let reader = Task.detached {
        try InstallationScan(query: match, resolvedPath: resolvedPath, registered: registered)
      }
      let scan = try await withTaskCancellationHandler {
        try await reader.value
      } onCancel: {
        reader.cancel()
      }
      try check()
      issues = scan.issues
      for app in scan.installations { catalog[app] = [] }
    }
    for process in NSWorkspace.shared.runningApplications where process.activationPolicy != .prohibited {
      try check()
      guard let instance = MacInstance(process), instance.app.matches(match, resolvedPath: resolvedPath) else {
        continue
      }
      catalog[instance.app, default: []].append(instance.json)
    }
    var result: JSON = [:]
    let rows: [JSON] = catalog.keys.sorted { $0.path < $1.path }.compactMap { app in
      let instances = catalog[app] ?? []
      guard running == nil || running == !instances.isEmpty else { return nil }
      if app.path == resolvedPath { result["resolvedPath"] = app.path }
      return ["app": app.json, "instances": instances]
    }
    let scope =
      "Search covers verifiable running GUI applications and non-hidden .app bundles in standard Applications folders. Other installation locations require an explicit path or registered bundle identifier."
    result["apps"] = rows
    result["complete"] = issues.isEmpty
    result["issues"] = issues + (running != true ? [scope] : [])
    return result
  }
}
