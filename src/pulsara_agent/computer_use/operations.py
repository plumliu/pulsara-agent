"""One dispatch path from validated JS arguments to platform-neutral commands."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pulsara_agent.identity import random_id

from .discovery import apps, instances, resolve_app, resolve_target, windows
from .features import status_fields
from .observations import element, element_at, find, observe, pixels
from .results import Answer, Problem, notes, obj, text

if TYPE_CHECKING:
    from .runtime import Call


async def _status(call: Call, options: dict) -> Answer:
    owner = call.runtime
    reply = await call.send("status", options)
    target = owner.selection.target if owner.selection else None
    confirmed = bool(
        target
        and call.cell.selection is owner.selection
        and call.cell.confirmed
        and not call.cell.failed_select
        and not call.cell.revoked.is_set()
    )
    sample = call.cell.current if confirmed else None
    meta, summary, features = status_fields(
        reply,
        options=options,
        target=target,
        confirmed=confirmed,
        held=owner.held,
        observation_id=sample.observation_id if sample else None,
        has_image=bool(sample and sample.image),
    )
    return Answer(meta, [text(summary), *map(obj, features)], target)


def _action(method: str, reply: dict, target: dict | None = None) -> Answer:
    effect = reply["effect"]
    if effect.get("dispatch") not in {"sent", "none"}:
        raise Problem("未收到可靠的动作结算。请核实当前状态，不要自动重试。")
    messages = notes(reply)
    if effect["dispatch"] == "sent":
        if method == "paste":
            summary = (
                "已确认目标接收粘贴内容。"
                if effect.get("consumed") is True
                else "粘贴已派发，效果未确认。请先核实目标内容，勿重复粘贴。"
            )
            messages.insert(0, summary)
        elif "valueMatches" in effect:
            match = effect["valueMatches"]
            if match is True:
                messages.append("控件当前值与写入值一致。")
            elif match is False:
                messages.append(
                    "已派发，控件当前值与写入值不同。请检查目标，勿直接重写。"
                )
            else:
                messages.append("已派发，无法读回控件值。请先核对结果。")
    return Answer({"effect": effect}, list(map(text, messages)), target)


async def _launch(call: Call, selector: dict | str) -> Answer:
    app = await resolve_app(call, selector)
    native = call.inventory.apps.resolve(app["appId"])
    reply = await call.send("launch", {"app": native})
    launched = call.inventory.app({"app": native, "instances": reply["instances"]})
    running = launched["instances"]
    answer = _action(call.method, reply)
    answer.meta["outcome"] = reply["outcome"]
    if len(running) == 1:
        answer.target = running[0]["target"]
    else:
        answer.content.extend(map(obj, running))
    return answer


async def _hit(call: Call, target: dict, value) -> dict:
    if (
        isinstance(value, list)
        or isinstance(value, dict)
        and ("normalized" in value or "pixel" in value)
    ):
        return call.cell.point(value)
    return {"element": await element(call, target, value)}


async def _input(call: Call, args: list) -> Answer:
    method = call.method
    pointer = method in ("move", "click", "drag", "scroll")
    optional = 2 if method in ("drag", "scroll") else 1
    options = dict(args[optional]) if len(args) > optional else {}
    needs_window = (
        pointer
        or options.get("route") == "system"
        or (method == "down" and "button" in args[0])
    )
    target = call.selected(window=needs_window)
    data = call.inventory.targeted(target)
    if "expectFocus" in options:
        options["expectFocus"] = await element(call, target, options["expectFocus"])
    data["options"] = options
    if method == "drag":
        data["from"] = await _hit(call, target, args[0])
        data["to"] = await _hit(call, target, args[1])
    elif method == "move":
        if isinstance(args[0], dict) and "by" in args[0]:
            data["to"] = args[0]
        else:
            data["to"] = await _hit(call, target, args[0])
    elif method in ("click", "scroll"):
        data["at"] = await _hit(call, target, args[0])
        if method == "scroll":
            data["delta"] = args[1]
    elif method == "down":
        data["input"] = args[0]
    elif method == "pressKey":
        data["chord"] = args[0]
    else:
        data["text"] = args[0]
    return _action(method, await call.send_input(data), target)


async def _semantic(call: Call, args: list) -> Answer:
    target = call.selected()
    data = call.inventory.targeted(target)
    data["element"] = await element(call, target, args[0])
    if call.method == "perform":
        data["name"] = args[1]
        if len(args) == 3:
            data["argument"] = args[2]
    elif call.method == "setValue":
        data["value"] = args[1]
    elif call.method == "selectText":
        data["text"] = args[1]
        data["options"] = args[2] if len(args) == 3 else {}
    reply = await call.send(call.method, data)
    if call.method == "actions":
        return Answer(
            {"complete": reply["complete"]},
            [obj({"actions": reply["actions"]}), *map(text, notes(reply))],
            target,
        )
    return _action(call.method, reply, target)


async def execute(call: Call, args: list) -> Answer:
    method = call.method
    if method == "status":
        return await _status(call, args[0] if args else {})
    if method == "apps":
        return (await apps(call, args[0] if args else {})).answer()
    if method == "windows":
        if not args and not call.cell.selection:
            raise Problem(
                "windows() 需要已选实例。可直接用 computer.windows(应用全名) 或 computer.windows({path}) 枚举窗口。"
            )
        ids = await instances(call, args[0] if args else None, allow_empty=True)
        call.target = None
        listing = await windows(call, ids)
        chosen = call.cell.selection
        if (
            listing.complete
            and chosen
            and "windowId" in chosen.target
            and chosen.target["instanceId"] in ids
            and all(row["target"] != chosen.target for row in listing.rows)
        ):
            listing.issues.append(
                "当前选中的窗口已不在该实例的窗口列表中，未自动切换。"
                "请核对候选后用 computer.select(part.value.target) 重新选窗。"
                if listing.rows
                else "当前选中的窗口已不在该实例的窗口列表中。请等待窗口出现后重新选择。"
            )
        return listing.answer()
    if method == "launch":
        return await _launch(call, args[0])
    if method == "select":
        target = await resolve_target(call, args[0])
        if any(item["target"] != target for item in call.runtime.held):
            raise Problem(
                "仍按住其他目标的输入，未切换。请先用 computer.releaseAll() 释放。"
            )
        return await observe(
            call, target, args[1] if len(args) > 1 else {}, selecting=True
        )
    if method == "observe":
        return await observe(call, call.selected(), args[0] if args else {})
    if method == "pixels":
        return await pixels(call, *args)
    if method == "find":
        return await find(call, *args)
    if method == "elementAt":
        return await element_at(call, *args)
    if method == "waitFor":
        from .waiting import wait_for

        return await wait_for(call, *args)
    if method == "actionSchema":
        reply = await call.send(method, {"name": args[0]})
        return Answer(content=[obj(reply["parameters"])])
    if method in ("show", "activate"):
        target = call.selected()
        data = call.inventory.targeted(target)
        if method == "show":
            data["observationId"] = random_id("observation")
        reply = await call.send(method, data)
        answer = _action(method, reply, target)
        if method == "show":
            answer.meta["restored"] = reply.get("restored")
            if reply.get("window"):
                restored = call.inventory.window(target["instanceId"], reply["window"])
                if restored["target"] != target:
                    answer.content.append(obj(restored))
        return answer
    if method in ("up", "releaseAll", "handoff"):
        data = (
            {"input": args[0]}
            if method == "up"
            else {"reason": args[0]}
            if method == "handoff"
            else {}
        )
        reply = await call.send(method, data)
        if method == "handoff":
            call.runtime.stop(by_user=True)
        return _action(method, reply)
    if method in ("actions", "perform", "invoke", "setValue", "selectText"):
        return await _semantic(call, args)
    if method in (
        "move",
        "click",
        "scroll",
        "drag",
        "typeText",
        "paste",
        "pressKey",
        "down",
    ):
        return await _input(call, args)
    raise ValueError("Unknown computer method")
