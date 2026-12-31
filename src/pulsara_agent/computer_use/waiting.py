"""Cancellation-aware observations. Only the final sample is a business result."""

from __future__ import annotations

from time import monotonic
from typing import TYPE_CHECKING

from .discovery import instances, windows
from .observations import matches, search
from .results import Answer, Problem, obj, text, unique

if TYPE_CHECKING:
    from .runtime import Call


def _satisfied(rows: list, complete: bool, test: str) -> bool:
    if test == "present":
        return bool(rows)
    if test == "absent":
        return complete and not rows
    return complete and len(rows) == 1


def _field(node: dict, name: str):
    if name in ("value", "name"):
        return node.get(name)
    return node["state"].get(name)


async def wait_for(call: Call, condition: dict, options: dict) -> Answer:
    started = monotonic()
    deadline = started + options["timeoutMs"] / 1000
    test = condition.get("is", "present")
    previous = None
    field = None
    if "changed" in condition:
        call.selected()
        previous = call.cell.sample(condition["since"])
        rows, complete = matches(call, previous, condition["changed"], [], base=True)
        baseline = unique(
            rows, complete, "基线控件", "请先完整观察，再用已知属性唯一定位该控件。"
        )
        field = condition["field"]
        old_value = _field(baseline, field)
        if old_value is None:
            raise Problem("基线字段未知，无法证明变化。请确认该控件属性可读。")

    while True:
        call.check()
        sample = None
        if "window" in condition or "foreground" in condition:
            if "foreground" in condition:
                target = call.inventory.window_target(condition["foreground"])
                listing = await windows(call, [target["instanceId"]])
                listing.rows = [w for w in listing.rows if w["target"] == target]
                if listing.complete and not listing.rows:
                    raise Problem("等待的前台窗口已关闭。请重新查询窗口。")
                if listing.rows:
                    listing.complete = listing.rows[0]["foreground"] is not None
                satisfied = any(w["foreground"] is True for w in listing.rows)
            else:
                filters = dict(condition["window"])
                ids = await instances(call, filters.pop("app", None), allow_empty=True)
                # The selected window supplies the search scope, not the match.
                call.target = None
                listing = await windows(call, ids, filters)
                satisfied = _satisfied(listing.rows, listing.complete, test)
            complete = listing.complete
            content = listing.parts()
        else:
            target = call.selected()
            locator = condition.get("changed") or condition["element"]
            sample, rows, complete, issues = await search(
                call, target, locator, {}, previous=previous
            )
            if previous:
                current = unique(
                    rows, complete, "当前控件", "请重新观察并确认原控件仍在。"
                )
                if sample.previous.get(current["index"]) != baseline["index"]:
                    raise Problem(
                        "无法确认等待期间仍是同一个控件。请重新观察，不要重发先前动作。"
                    )
                value = _field(current, field)
                if value is None:
                    complete = False
                    issues.append("当前字段不可读，无法证明变化。")
                satisfied = value is not None and (
                    isinstance(value, bool) != isinstance(old_value, bool)
                    or value != old_value
                )
            else:
                satisfied = _satisfied(rows, complete, test)
            content = [obj({"matches": rows}), *map(text, issues)]
        now = monotonic()
        if satisfied or now >= deadline:
            meta = {
                "elapsedMs": int((now - started) * 1000),
                "complete": complete,
                "satisfied": satisfied,
            }
            if sample:
                meta["observationId"] = sample.observation_id
            if not satisfied:
                meta["reason"] = "timeout" if complete else "incomplete"
            if not content:
                content = [
                    text("当前没有匹配的窗口。" if complete else "未能完整读取窗口。")
                ]
            return Answer(meta, content, call.target)
        if sample:
            await call.discard(sample.observation_id)
        # AX has no general notification for an arbitrary text/role predicate.
        # Yield the desktop between reads. A zero timeout always reads once.
        await call.wait(min(0.1, max(0.0, deadline - monotonic())))
