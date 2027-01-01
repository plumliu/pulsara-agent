"""Read-only status projection. The live desktop still gates every dispatch."""

from __future__ import annotations

from collections.abc import Iterator

from .schema import COMPUTER_METHODS, READ_ONLY_METHODS


USER_TAKEOVER = (
    "用户已接管桌面，请停止本轮桌面操作。"
    "用户发消息开启下一轮对话时会自动恢复控制，届时请重新选择窗口并核实当前状态。"
)
_GRANTS = {"accessibility": "辅助功能", "capture": "屏幕捕捉"}
_GRANT_STATES = {
    "required": "权限未授予",
    "unavailable": "不可用",
    "unknown": "权限未知",
}


def _cases(method: str) -> Iterator[dict]:
    # Each route is paired with its real scope (§11.1). There is no app/system
    # input, app screenshot, implicit button release route or desktop capture.
    if method in (
        "status",
        "apps",
        "windows",
        "launch",
        "actionSchema",
        "releaseAll",
        "handoff",
    ):
        yield {"scope": "desktop"}
    elif method in ("select", "observe"):
        if method == "select":
            yield {"scope": "app", "branch": "bind"}
            yield {"scope": "window", "branch": "bind"}
        yield {"scope": "app", "branch": "tree"}
        yield {"scope": "window", "branch": "tree"}
        yield {"scope": "window", "branch": "screenshot"}
    elif method == "waitFor":
        yield {"scope": "desktop", "branch": "window"}
        yield {"scope": "desktop", "branch": "foreground"}
        yield {"scope": "app", "branch": "element"}
        yield {"scope": "window", "branch": "element"}
        yield {"scope": "app", "branch": "changed"}
        yield {"scope": "window", "branch": "changed"}
    elif method in ("pixels", "elementAt"):
        yield {"scope": "window"}
    elif method in (
        "show",
        "activate",
        "find",
        "actions",
        "perform",
        "invoke",
        "setValue",
        "selectText",
    ):
        yield {"scope": "app"}
        yield {"scope": "window"}
    elif method in ("typeText", "paste", "pressKey", "down"):
        key = {"branch": "key"} if method == "down" else {}
        yield {"scope": "app", "route": "direct", **key}
        yield {"scope": "window", "route": "direct", **key}
        yield {"scope": "window", "route": "system", **key}
        if method == "down":
            yield {"scope": "window", "route": "direct", "branch": "button"}
            yield {"scope": "window", "route": "system", "branch": "button"}
    elif method in ("click", "scroll", "drag"):
        yield {"scope": "window", "route": "direct"}
        yield {"scope": "window", "route": "system"}
    elif method == "move":
        yield {"scope": "window", "route": "direct", "branch": "absolute"}
        yield {"scope": "window", "route": "system", "branch": "absolute"}
        yield {"scope": "window", "route": "direct", "branch": "relative"}
        yield {"scope": "window", "route": "system", "branch": "relative"}
    elif method == "up":
        yield {"scope": "held", "branch": "key"}
        yield {"scope": "held", "branch": "button"}


def _dependencies(method: str, case: dict) -> list[str]:
    # Driver.route checks Accessibility for live targets on both input routes.
    if method in (
        "status",
        "releaseAll",
        "up",
        "apps",
        "actionSchema",
        "handoff",
        "launch",
    ):
        return []
    if case.get("branch") == "screenshot" or method == "pixels":
        return ["accessibility", "capture"]
    return ["accessibility"]


def _desktop_block(
    meta: dict, interactive: bool | None
) -> tuple[bool | None, str] | None:
    if meta["platform"] in ("windows", "linux"):
        return False, "此桌面平台尚无可用的原生后端。"
    if not meta["connected"]:
        return False, "未连接原生桌面，请检查 Pulsara 桌面端。"
    if meta["control"] == "user":
        return False, (
            "桌面已锁定，请等待用户解锁。" if meta["locked"] else ""
        ) + USER_TAKEOVER
    if meta["locked"] is True:
        return False, "桌面已锁定，请等待用户解锁后重新选择目标。"
    if interactive is False and meta["locked"] is False:
        return False, "当前没有可交互的桌面。请检查登录会话。"
    if (
        meta["platform"] is None
        or meta["control"] == "unknown"
        or meta["locked"] is None
    ):
        return None, "无法确认平台、控制权或解锁状态，请检查桌面。"
    return None


def _availability(
    row: dict,
    meta: dict,
    target: dict | None,
    has_image: bool,
    block: tuple[bool | None, str] | None,
) -> tuple[bool | None, str]:
    method, scope, held = row["method"], row["scope"], meta["held"]
    if method == "status":
        return True, ""
    # Original-route cleanup remains reachable after revocation or takeover.
    if method in ("releaseAll", "up") and meta["connected"] and row["supported"]:
        if method == "up" and not any(row["branch"] in entry for entry in held):
            return False, "当前没有持有对应的按键或鼠标按钮。"
        return True, ""
    if block:
        return block
    if scope in ("app", "window") and method != "select":
        if not target or target.get("kind") != "DESKTOP_" + scope.upper():
            return (
                False,
                "请先选择应用范围。" if scope == "app" else "请先选择具体窗口。",
            )
        if method != "observe" and not meta["selectionConfirmed"]:
            return False, "目标已选中，请先原样返回完整观察，在下一 Cell 核对。"
    if method == "pixels" and (not has_image or "observationId" not in meta):
        return False, "尚无有效截图，请先请求窗口截图。"
    if held and method not in READ_ONLY_METHODS and method != "handoff":
        if (
            method == "launch"
            or (
                method == "select"
                and target
                and target.get("kind") != "DESKTOP_" + scope.upper()
            )
            or any(
                entry["uncertain"]
                or entry["target"] != target
                or ("route" in row and row["route"] != entry["route"])
                for entry in held
            )
        ):
            return False, "输入仍在持有或释放未确认，请先检查并释放。"
    missing = [name for name in row["grants"] if meta["grants"][name] != "granted"]
    if missing:
        states = meta["grants"]
        reason = "，".join(
            _GRANTS[name] + _GRANT_STATES[states[name]] for name in missing
        )
        return (
            None if all(states[name] == "unknown" for name in missing) else False
        ), reason
    return True, ""


def feature_rows(
    meta: dict,
    *,
    target: dict | None,
    has_image: bool = False,
    interactive: bool | None = None,
) -> list[dict]:
    """Compute per-combination facts from a normalized status and live selection."""
    platform = meta["platform"]
    block = _desktop_block(meta, interactive)
    rows = []
    for method in COMPUTER_METHODS:
        for case in _cases(method):
            row = {"method": method, **case, "grants": _dependencies(method, case)}
            row["supported"] = method == "status" or (
                platform == "macos" if platform else None
            )
            row["available"], reason = _availability(
                row, meta, target, has_image, block
            )
            if reason:
                row["reason"] = reason
            rows.append(row)
    return rows


def _grants(reply: dict, connected: bool) -> dict:
    result = {}
    for name in _GRANTS:
        value = reply.get(name)
        if not connected:
            state = "unavailable"
        elif type(value) is bool:
            state = "granted" if value else "required"
        else:
            state = "unknown"
        result[name] = state
    return result


def status_fields(
    reply: dict,
    *,
    options: dict,
    target: dict | None,
    confirmed: bool,
    held: list[dict],
    observation_id: str | None,
    has_image: bool = False,
) -> tuple[dict, str, list[dict]]:
    """Project only public status facts. Never query a device or infer the Kernel OS."""
    platform = reply.get("platform")
    control = reply.get("control")
    locked = reply.get("locked")
    connected = reply.get("connected") is True
    meta = {
        "platform": platform if platform in ("macos", "windows", "linux") else None,
        "connected": connected,
        "locked": locked if type(locked) is bool else None,
        "control": control if connected and control in ("agent", "user") else "unknown",
        "held": held,
        "grants": _grants(reply, connected),
        "selectionConfirmed": False,
    }
    block = _desktop_block(meta, reply.get("interactive"))
    if target and not block:
        meta["selectionConfirmed"] = confirmed
        if observation_id is not None:
            meta["observationId"] = observation_id
    if options.get("keys") and connected:
        for field in ("keys", "modifiers"):
            names = reply.get(field)
            if isinstance(names, list) and all(isinstance(name, str) for name in names):
                meta[field] = names
    if block:
        text = block[1]
    elif meta["grants"]["accessibility"] != "granted":
        text = "桌面已连接。"
    elif not target:
        text = "桌面已连接，尚未选择目标。请用 computer.select 选择应用或窗口。"
    elif not confirmed:
        text = (
            "已选中目标，本 Cell 尚未确认。可在新 Cell 原样 return (await computer.observe()).content，"
            "核对后继续。"
        )
    else:
        text = "桌面已连接，当前目标已确认。"
    if not block:
        for name, state in meta["grants"].items():
            if state != "granted":
                text += _GRANTS[name] + _GRANT_STATES[state] + "。"
        if "required" in meta["grants"].values():
            text += "需要时请用户在 Pulsara 设置 → 通用 → 系统权限中授权。"
    if held:
        text += "存在持有输入，请检查 held 并用 up 或 releaseAll 释放。"
    for field in ("issues", "warnings"):
        messages = reply.get(field)
        if isinstance(messages, list):
            text += "".join(
                f"\n{message}" for message in messages if isinstance(message, str)
            )
    rows = (
        feature_rows(
            meta,
            target=target,
            has_image=has_image,
            interactive=reply.get("interactive"),
        )
        if options.get("features")
        else []
    )
    return meta, text, rows
