import AppKit
import ApplicationServices

struct HeldInput {
  let owner: String
  let cell: String
  let target: NativeTarget
  let route: String
  let key: String?
  let button: String?
  let flags: CGEventFlags
  var uncertain: Bool
  let pointer: PointerHold?
  let receiver: AXUIElement?
  let release: @MainActor () throws -> Void

  var json: JSON {
    var result: JSON = [
      "target": target.identity["target"] as Any? ?? NSNull(),
      "route": route, "uncertain": uncertain,
    ]
    result["key"] = key
    result["button"] = button
    return result
  }
}

extension Driver {
  var heldFlags: CGEventFlags {
    held.reduce(CGEventFlags()) { $0.union($1.flags) }
  }

  func recordDown(
    target: NativeTarget, route: String, key: String? = nil,
    button: String? = nil, flags: CGEventFlags = [], uncertain: Bool = false,
    pointer: PointerHold? = nil, receiver: AXUIElement? = nil,
    release: @escaping @MainActor () throws -> Void
  ) {
    held.append(
      HeldInput(
        owner: owner, cell: cellID, target: target, route: route,
        key: key, button: button, flags: flags, uncertain: uncertain,
        pointer: pointer, receiver: receiver, release: release))
  }

  func heldBy(_ session: String) -> [JSON] {
    held.filter { $0.owner == session }.map(\.json)
  }

  func allowInput(_ target: NativeTarget?, route: String?) throws {
    for input in held {
      guard !input.uncertain, input.owner == owner,
        target?.sameObject(as: input.target) == true,
        route == nil || route == input.route
      else {
        throw NativeError(
          "input_conflict",
          "Release held inputs with their original owner before changing target or route.")
      }
    }
  }

  // No fresh input is generated without an actual original press. Closures
  // own the native pairing data and revalidate the destination of direct ups.
  func releaseInputs(owner session: String?, cell: String? = nil, input: JSON? = nil) throws -> JSON
  {
    let key = try (input?["key"] as? String).map(canonicalKey)
    let button = input?["button"] as? String
    if let input {
      guard input.count == 1, (key != nil) != (button != nil) else { throw NativeError.invalid }
    }
    var released: [JSON] = []
    var issue: Error?
    var route = "control"
    for index in held.indices.reversed() {
      let item = held[index]
      guard session == nil || item.owner == session,
        cell == nil || item.cell == cell,
        input == nil || (item.key == key && item.button == button)
      else { continue }
      if input != nil { route = item.route }
      do {
        try item.release()
        released.append(item.json)
        held.remove(at: index)
      } catch {
        issue = error
        // No direct event can be sent to a terminated process or a reused PID.
        if item.route == "direct" && item.target.app.isTerminated {
          held.remove(at: index)
        } else {
          held[index].uncertain = true
        }
      }
    }
    var effect: JSON = [
      "dispatch": released.isEmpty ? "none" : "sent", "via": route, "released": released,
    ]
    if let issue {
      effect["dispatch"] = released.isEmpty ? "unknown" : "partial"
      let reason = (issue as? NativeError)?.message ?? "Original input route is unavailable."
      throw NativeError(
        "input_conflict",
        "Release could not be confirmed. Check the device before continuing. \(reason)"
      ).withEffect(effect)
    }
    if input != nil && released.isEmpty {
      throw NativeError(
        "input_conflict", "No matching input is held by this owner. Check status()."
      ).withEffect(effect)
    }
    return ["effect": effect]
  }
}
