import AppKit
import ApplicationServices

@MainActor final class Session {
  let windows = WindowStore()
  var samples: [String: Snapshot] = [:]
  var selectedText: VerifiedSelection?
}

struct Command {
  let requestID: String
  let owner: String
  let cellID: String
  let method: String
  let data: JSON

  // Electron validates canonical IDs and owns desktop control.
  // Swift only compares its parent-issued identities; it never allocates IDs.
  init(_ fields: JSON) throws {
    guard fields.count == 6, let request = fields["requestId"] as? String, !request.isEmpty,
      let session = fields["sessionId"] as? String, !session.isEmpty,
      let cell = fields["cellId"] as? String, !cell.isEmpty,
      let call = fields["callId"] as? String, !call.isEmpty,
      let method = fields["method"] as? String,
      let data = fields["data"] as? JSON
    else { throw NativeError.invalid }
    self.requestID = request
    self.owner = session
    self.cellID = cell
    self.method = method
    self.data = data
  }

  func argument(_ key: String) throws -> Any {
    guard let value = data[key] else { throw NativeError.invalid }
    return value
  }

  func observation() throws -> String {
    guard let id = data["observationId"] as? String, !id.isEmpty else { throw NativeError.invalid }
    return id
  }

  func point(_ key: String) throws -> JSON {
    guard let point = data[key] as? JSON else { throw NativeError.invalid }
    if let element = point["element"] as? JSON {
      guard point.count == 1 else { throw NativeError.invalid }
      return element
    }
    return point
  }

  var mutating: Bool {
    switch method {
    case "launch", "activate", "show", "perform", "invoke", "setValue", "selectText",
      "click", "move", "scroll", "drag", "typeText", "paste", "pressKey", "down":
      return true
    default: return false
    }
  }
}

// The pipe admits work in order. All AppKit and AX references stay on this
// actor. During await, only the cancellation/ownership monitor may run.
@MainActor final class Driver {
  private var sessions: [String: Session] = [:]
  private(set) var requestID = ""
  private(set) var observationID: String?
  private(set) var owner = ""
  private(set) var cellID = ""
  var session: Session {
    if let found = sessions[owner] { return found }
    let fresh = Session()
    sessions[owner] = fresh
    return fresh
  }
  var windows: WindowStore { session.windows }
  var selectedText: VerifiedSelection? {
    get { session.selectedText }
    set { session.selectedText = newValue }
  }
  var held: [HeldInput] = []
  private var activity: SystemInputActivity?
  private var needsAX = false
  private(set) var running = false

  func check() throws {
    guard !Task.isCancelled else { throw NativeError.cancelled }
    try checkDesktop()
  }

  private func checkDesktop() throws {
    try DesktopState().requireInteractive()
    if needsAX && !AXIsProcessTrusted() {
      throw NativeError(
        "permission_required", "Enable Accessibility for Pulsara in System Settings.",
        meta: ["requiredGrant": "accessibility"])
    }
    try activity?.check()
  }

  func stopHeldIfNecessary() -> JSON? {
    guard !running, let first = held.first, !first.uncertain else { return nil }
    owner = first.owner
    do {
      needsAX = true
      // This can run in a queued call's task. Its cancellation has no
      // authority to release a different cell's or session's held inputs.
      try checkDesktop()
      try windows.checkLifetime(first.target)
      for input in held {
        if let receiver = input.receiver, input.target.window == nil,
          !axHasPID(receiver, input.target.pid) || (try? AXKind(receiver).isWindow) != true
        {
          throw NativeError("stale_target", "The input receiver was closed.")
        }
      }
      return nil
    } catch {
      _ = try? releaseInputs(owner: first.owner)
      session.samples.removeAll()
      invalidateSelectedText()
      return [
        "stopped": first.owner, "reason": (error as? NativeError)?.code ?? "unavailable",
        "held": heldBy(first.owner),
      ]
    }
  }

  func shutdown() {
    if let first = held.first {
      owner = first.owner
      _ = try? releaseInputs(owner: nil)
    }
    sessions.removeAll()
  }

  func run(_ request: Command) async -> JSON {
    precondition(!running)
    running = true
    defer { running = false }
    owner = request.owner
    cellID = request.cellID
    requestID = request.requestID
    observationID = request.data["observationId"] as? String
    let fact =
      request.mutating || !held.isEmpty
        || ["up", "releaseAll", "closeSession"].contains(request.method)
      ? EffectSample() : nil
    var reply: JSON
    do {
      if held.isEmpty { activity = SystemInputActivity(request) }
      reply = try await route(request)
      reply["ok"] = true
    } catch {
      let problem =
        error as? NativeError
        ?? (error is CancellationError
          ? .cancelled
          : NativeError(
            "native_error", "Native desktop operation failed. Check the target before continuing."))
      reply = problem.meta
      reply["ok"] = false
      reply["error"] = ["code": problem.code, "message": problem.message]
      if ["permission_required", "denied", "locked", "interference", "stale_target", "cancelled"]
        .contains(problem.code),
        held.contains(where: { $0.owner == owner })
      {
        let onlyCell = problem.code == "cancelled" ? cellID : nil
        do {
          let cleanup = try releaseInputs(owner: owner, cell: onlyCell)
          if let result = cleanup["effect"] as? JSON,
            let released = result["released"] as? [JSON], !released.isEmpty
          {
            var effect = reply["effect"] as? JSON ?? result
            effect["released"] = released
            reply["effect"] = effect
          }
        } catch {
          let cleanup = error as? NativeError
          var effect = reply["effect"] as? JSON ?? ["via": "control"]
          effect["dispatch"] = "unknown"
          effect["released"] = (cleanup?.meta["effect"] as? JSON)?["released"]
          reply["effect"] = effect
          reply["error"] = [
            "code": problem.code,
            "message": problem.message + " Input release is uncertain. Check the device.",
          ]
        }
      }
    }
    if let effect = reply["effect"] as? JSON { reply["effect"] = fact?.complete(effect) ?? effect }
    if (request.method == "status" || request.method == "observe" || request.method == "windows"
        || request.mutating || reply["ok"] as? Bool == false),
       !Task.isCancelled, reply["locked"] as? Bool != true, DesktopState.systemDialogVisible() {
      reply["systemDialog"] = true
    }
    if held.isEmpty { activity = nil }
    reply["held"] = heldBy(owner)
    reply["requestId"] = request.requestID
    return reply
  }

  private func route(_ request: Command) async throws -> JSON {
    let data = request.data
    let method = request.method
    switch method {
    case "status":
      let current = DesktopState()
      var status: JSON = [
        "parentPid": getppid(), "uid": getuid(), "platform": "macos",
        "interactive": current.interactive, "locked": current.locked as Any? ?? NSNull(),
        "accessibility": AXIsProcessTrusted(), "capture": CGPreflightScreenCaptureAccess(),
      ]
      if data["keys"] as? Bool == true {
        status["keys"] = keyNames
        status["modifiers"] = modifierNames
        status["warnings"] = [
          "On macOS letters, digits and punctuation name physical ANSI key positions. Plus is keypad +. The active keyboard layout determines characters. Use typeText for text."
        ]
      }
      return status
    case "forget":
      guard let ids = data["observationIds"] as? [String] else { throw NativeError.invalid }
      for id in ids { sessions[owner]?.samples.removeValue(forKey: id) }
      return [:]
    case "closeSession":
      defer { sessions.removeValue(forKey: owner) }
      return try releaseInputs(owner: owner)
    case "releaseAll":
      return try releaseInputs(owner: owner, cell: data["onlyCell"] as? Bool == true ? cellID : nil)
    case "up":
      guard data.count == 1, let input = data["input"] as? JSON else { throw NativeError.invalid }
      return try releaseInputs(owner: owner, input: input)
    default: break
    }

    needsAX = !["actionSchema", "apps", "launch"].contains(method)
    try check()
    if method == "actionSchema" {
      return try semantic(method, [request.argument("name")], target: nil)
    }
    if method == "apps" || method == "launch" {
      if method == "launch" { try allowInput(nil, route: nil) }
      return try await windows.request(method, data, target: nil, observationId: nil, check: check)
    }
    if method == "windows" {
      let app = try windows.resolve(["instance": request.argument("instance")]).target
      return try await windows.request(
        method, data, target: app, observationId: request.observation(), check: check)
    }
    guard let business = data["target"] as? JSON, business["instanceId"] is String,
      let kind = business["kind"] as? String,
      (kind == "DESKTOP_WINDOW" && data["window"] is JSON && business["windowId"] is String)
        || (kind == "DESKTOP_APP" && data["window"] == nil && business["windowId"] == nil)
    else { throw NativeError.invalid }
    let (target, rows) = try windows.resolve(
      data.filter { ["target", "instance", "window"].contains($0.key) },
      observing: method == "observe" ? observationID : nil)
    let options = data["options"] as? JSON ?? [:]
    let route = options["route"] as? String ?? "direct"
    let input = ["typeText", "paste", "pressKey", "drag", "click", "move", "scroll", "down"]
      .contains(method)
    if input {
      guard route == "direct" || (route == "system" && target.window != nil) else {
        throw NativeError.invalid
      }
    }
    if request.mutating || (method == "observe" && held.first?.owner == owner) {
      try allowInput(target, route: input ? route : nil)
    }
    try check()
    switch method {
    case "observe":
      var result = try await sample(data, target: target, id: request.observation())
      if let selected = data["window"] as? JSON {
        result["windows"] = rows.filter { row in
          (row["ref"] as? NSDictionary)?.isEqual(to: selected) == true || row["modal"] as? Bool == true
        }
      }
      return result
    case "elementAt": return try hit(data, target: target, id: request.observation())
    case "show", "activate":
      invalidateSelectedText()
      return try await windows.request(
        method, data, target: target, observationId: data["observationId"] as? String, check: check)
    case "actions", "invoke", "perform", "setValue", "selectText":
      var args = [try request.argument("element")]
      switch method {
      case "perform":
        args.append(try request.argument("name"))
        if let argument = data["argument"] { args.append(argument) }
      case "setValue": args.append(try request.argument("value"))
      case "selectText": args += [try request.argument("text"), options]
      default: break
      }
      return try semantic(method, args, target: target)
    case "typeText", "paste", "pressKey":
      return try await keyboard(
        method, [request.argument(method == "pressKey" ? "chord" : "text"), options], target: target
      )
    case "down":
      guard let input = data["input"] as? JSON, input.count == 1 else { throw NativeError.invalid }
      if input["key"] is String {
        return try await keyboard(method, [input, options], target: target)
      }
      guard input["button"] is String else { throw NativeError.invalid }
      return try await pointer(method, [input, options], target: target)
    case "click", "move", "scroll", "drag":
      var args: [Any] = [
        try request.point(method == "drag" ? "from" : method == "move" ? "to" : "at")
      ]
      if method == "drag" { args.append(try request.point("to")) }
      if method == "scroll" { args.append(try request.argument("delta")) }
      args.append(options)
      return try await pointer(method, args, target: target)
    default: throw NativeError.invalid
    }
  }
}
