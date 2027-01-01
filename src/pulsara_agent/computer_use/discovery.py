"""Translate installation, running instance and exact window selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pulsara_agent.identity import random_id

from .results import Answer, IncompleteRead, Problem, notes, obj, text, unique

if TYPE_CHECKING:
    from .runtime import Call


@dataclass(slots=True)
class Listing:
    rows: list[dict]
    complete: bool
    issues: list[str]
    resolved_path: str | None = None

    def parts(self) -> list[dict]:
        return [
            *(obj(row) for row in self.rows),
            *(text(issue) for issue in dict.fromkeys(self.issues)),
        ]

    def answer(self) -> Answer:
        return Answer({"complete": self.complete}, self.parts())

    def only(self, what: str, next_step: str) -> dict:
        if not self.complete and self.issues:
            next_step += " " + " ".join(self.issues)
        return unique(self.rows, self.complete, what, next_step)


async def apps(call: Call, options: dict) -> Listing:
    response = await call.send("apps", options)
    return Listing(
        [call.inventory.app(item) for item in response["apps"]],
        response["complete"],
        notes(response),
        response.get("resolvedPath"),
    )


async def resolve_app(call: Call, selector: str | dict) -> dict:
    if isinstance(selector, str):
        selector = {"name": selector}
    if "instanceId" in selector:
        instance = call.inventory.instances.resolve(selector["instanceId"])
        return call.inventory.app({"app": instance["app"], "instances": [instance]})
    key, value = next(iter(selector.items()))
    if key == "appId":
        app = call.inventory.apps.resolve(value)
        query = app.get("path") or app.get("platformId") or app["name"]
    else:
        query = value
    found = await apps(call, {"query": query})
    if key == "path" and found.resolved_path:
        value = found.resolved_path
    found.rows = [row for row in found.rows if row.get(key) == value]
    # An explicit installation ID is unique even when part of the
    # installation catalog was inaccessible to the user.
    if key == "appId" and len(found.rows) == 1:
        return found.rows[0]
    hint = "请用 computer.apps({query: ...}) 核对安装项，再指定 appId。"
    if key == "name" and not found.rows:
        example = {
            "select": "select({app:{path}})",
            "launch": "launch({path})",
        }.get(call.method, "windows({path})")
        hint = (
            f"字符串按应用全名匹配。绝对路径用 computer.{example}。"
            "不确定名称时用 computer.apps({query: ...})。"
        )
    return found.only("应用", hint)


async def instances(
    call: Call, selector: str | dict | None, *, allow_empty=False
) -> list[str]:
    if selector is None:
        return [call.selected()["instanceId"]]
    app = await resolve_app(call, selector)
    if not app["instances"] and not allow_empty:
        raise Problem(
            "应用未运行。可显式用 computer.launch(...) 启动并等待窗口。",
            candidates=[app],
        )
    return [entry["target"]["instanceId"] for entry in app["instances"]]


async def windows(
    call: Call, instance_ids: list[str], filters: dict | None = None
) -> Listing:
    result = Listing([], True, [])
    sampled = False
    for instance_id in instance_ids:
        try:
            response = await call.send(
                "windows",
                {
                    "instance": call.inventory.instances.resolve(instance_id),
                    "observationId": random_id("observation"),
                },
                multi_instance=len(instance_ids) > 1,
            )
        except IncompleteRead as exc:
            result.complete = False
            result.issues.append(f"{instance_id} 窗口读取不完整。{exc}")
            continue
        sampled = True
        result.complete &= response["complete"]
        result.issues.extend(notes(response))
        for row in response["windows"]:
            window = call.inventory.window(instance_id, row)
            if filters:
                if any(
                    window[key] is not None and window[key] != value
                    for key, value in filters.items()
                ):
                    continue
                if any(window[key] is None for key in filters):
                    result.complete = False
                    result.issues.append("部分窗口属性未知，无法确定是否符合筛选条件。")
                    continue
            result.rows.append(window)
    if instance_ids and not sampled:
        raise IncompleteRead(" ".join(result.issues))
    return result


async def resolve_target(call: Call, selector: str | dict) -> dict:
    if isinstance(selector, str):
        selector = {"app": selector}
    if "windowId" in selector:
        target = call.inventory.window_target(selector["windowId"])
        if "instanceId" in selector and selector != target:
            raise Problem("窗口与给定实例不一致，未切换。请用 windows() 重新核对。")
        return target
    if selector.get("kind") == "DESKTOP_APP":
        call.inventory.instances.resolve(selector["instanceId"])
        return selector
    app = await resolve_app(call, selector["app"])
    if not app["instances"]:
        raise Problem(
            "应用未运行，未切换。可用 computer.launch(...) 启动并等待窗口。",
            candidates=[app],
        )
    if selector.get("scope") == "app":
        if len(app["instances"]) != 1:
            raise Problem(
                "应用有多个运行实例，未切换。请按 instanceId 选择。", candidates=[app]
            )
        return app["instances"][0]["target"]
    listing = await windows(
        call,
        [r["target"]["instanceId"] for r in app["instances"]],
        selector.get("window"),
    )
    window = listing.only(
        "窗口", "请用 computer.windows(...) 核对，再按 windowId 选择。"
    )
    return window["target"]
