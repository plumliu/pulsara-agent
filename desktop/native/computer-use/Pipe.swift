import AppKit
import ApplicationServices
import Foundation

private struct Pending {
  let owner: String
  let cleanup: Bool
  let task: Task<Void, Never>
}

// The parent owns admission and IDs. Only a private stream of parent commands
// is accepted. This reader stays off the main actor even during a synchronous
// AX call; cancellation sets the executing task's flag immediately.
final class Pipe: @unchecked Sendable {
  private let lock = NSLock()
  private var pending: [String: Pending] = [:]
  private var tail: Task<Void, Never>?
  private var closing = false
  private let driver: Driver
  @MainActor private var watch: Task<Void, Never>?

  @MainActor init(_ driver: Driver) { self.driver = driver }

  private func receive(_ line: Data) throws {
    guard let object = try JSONSerialization.jsonObject(with: line) as? JSON else {
      throw NativeError.invalid
    }
    if let id = object["cancel"] as? String, object.count == 1 {
      let current = lock.withLock { pending[id] }
      if let current, !current.cleanup { current.task.cancel() }
      return
    }
    let command = try Command(object)
    let cleanup = ["up", "closeSession", "releaseAll", "forget"].contains(command.method)
    try lock.withLock {
      guard !closing, pending[command.requestID] == nil else { throw NativeError.invalid }
      if command.method == "closeSession" {
        for active in pending.values where active.owner == command.owner && !active.cleanup {
          active.task.cancel()
        }
      }
      let previous = tail
      let task = Task { @MainActor in
        await previous?.value
        if let notice = driver.stopHeldIfNecessary() { stop(notice) }
        let reply = await driver.run(command)
        lock.withLock { _ = pending.removeValue(forKey: command.requestID) }
        send(reply, command: command)
        watchHeld()
      }
      tail = task
      pending[command.requestID] = Pending(owner: command.owner, cleanup: cleanup, task: task)
    }
  }

  @MainActor private func watchHeld() {
    guard watch == nil, !driver.held.isEmpty else { return }
    // Match the active display's refresh cadence while a physical input is
    // held across calls. No state sampling while the desktop is idle.
    let hz = NSScreen.main?.maximumFramesPerSecond ?? 0
    guard hz > 0 else { return }
    watch = Task { @MainActor in
      defer { watch = nil }
      while !driver.held.isEmpty && !Task.isCancelled {
        try? await Task.sleep(for: .seconds(1.0 / Double(hz)))
        if let notice = driver.stopHeldIfNecessary() {
          stop(notice)
          break
        }
      }
    }
  }

  @MainActor private func stop(_ notice: JSON) {
    // Do not let an already queued action race the stop travelling back to
    // Electron. Still process every release and close on its original owner.
    let reason = notice["reason"] as? String
    let global = reason == "locked" || reason == "permission_required"
    let active = lock.withLock {
      pending.values.filter { !$0.cleanup && (global || $0.owner == notice["stopped"] as? String) }
    }
    for item in active { item.task.cancel() }
    send(notice)
  }

  @MainActor private func send(_ value: JSON, command: Command? = nil) {
    guard !lock.withLock({ closing }) else { return }
    do {
      var bytes: Data
      if JSONSerialization.isValidJSONObject(value),
        let data = try? JSONSerialization.data(
          withJSONObject: value, options: .withoutEscapingSlashes),
        data.count <= cellByteLimit
      {
        bytes = data
      } else if let command {
        if let id = command.data["observationId"] as? String {
          driver.session.samples.removeValue(forKey: id)
        }
        // Preserve real effects even if the observation could not be encoded.
        var failure = value.filter {
          ["requestId", "held", "effect", "interference"].contains($0.key)
        }
        failure["ok"] = false
        failure["error"] = [
          "code": NativeError.exhausted.code, "message": NativeError.exhausted.message,
        ]
        bytes = try JSONSerialization.data(withJSONObject: failure)
      } else {
        throw NativeError.invalid
      }
      bytes.append(10)
      try FileHandle.standardOutput.write(contentsOf: bytes)
    } catch {
      close()
    }
  }

  fileprivate func close() {
    lock.lock()
    guard !closing else {
      lock.unlock()
      return
    }
    closing = true
    let active = pending.values.filter { !$0.cleanup }
    let last = tail
    lock.unlock()
    for item in active { item.task.cancel() }
    Task { @MainActor in
      await last?.value
      watch?.cancel()
      driver.shutdown()
      exit(EXIT_SUCCESS)
    }
  }

  func readCommands() {
    defer { close() }
    var buffer = [UInt8](repeating: 0, count: Int(BUFSIZ))
    var frame = Data()
    while true {
      let count = Darwin.read(STDIN_FILENO, &buffer, buffer.count)
      if count < 0 && errno == EINTR { continue }
      if count <= 0 { return }
      var start = 0
      while start < count {
        let end = buffer[start..<count].firstIndex(of: 10) ?? count
        guard end - start <= cellByteLimit - frame.count else { return }
        frame.append(contentsOf: buffer[start..<end])
        if end < count {
          do { try autoreleasepool { try receive(frame) } } catch { return }
          frame.removeAll(keepingCapacity: false)
        }
        start = end + 1
      }
    }
  }
}

#if !HELPER_TESTS
  @main struct ComputerUse {
    @MainActor static func main() {
      guard validParent() else { exit(EXIT_FAILURE) }
      signal(SIGPIPE, SIG_IGN)
      // AppKit window hit testing needs an initialized application connection.
      // A tree-only read must work before the first ScreenCaptureKit request.
      NSApplication.shared.setActivationPolicy(.prohibited)
      // Host UI only. A pipe command can neither request grants nor open settings.
      let args = CommandLine.arguments.dropFirst()
      if !args.isEmpty {
        guard args.first == "--system-permissions", args.count <= 2 else { exit(EXIT_FAILURE) }
        if args.count == 2 {
          switch args.last {
          case "accessibility":
            if !AXIsProcessTrusted() {
              let prompt = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
              _ = AXIsProcessTrustedWithOptions([prompt: true] as CFDictionary)
            }
          case "capture":
            if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }
          default: exit(EXIT_FAILURE)
          }
        }
        let grants = ["accessibility": AXIsProcessTrusted(), "capture": CGPreflightScreenCaptureAccess()]
        guard let output = try? JSONSerialization.data(withJSONObject: grants) else { exit(EXIT_FAILURE) }
        FileHandle.standardOutput.write(output)
        return
      }
      let pipe = Pipe(Driver())
      // A normal termination of the process group should drain the same input
      // ownership as pipe EOF. A forced kill still has unknown release status.
      let signals = [SIGINT, SIGTERM, SIGHUP].map { number in
        signal(number, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: number, queue: .global())
        source.setEventHandler { pipe.close() }
        source.activate()
        return source
      }
      DispatchQueue.global(qos: .userInitiated).async { pipe.readCommands() }
      withExtendedLifetime(signals) { RunLoop.main.run() }
    }
  }
#endif
