"""Read, project and locate. Only the desktop can validate a native reference."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import io
from typing import TYPE_CHECKING

from PIL import Image

from pulsara_agent.conversation_kernel.execution_watchdogs import KernelWatchdogOwner
from pulsara_agent.conversation_kernel.image_validation import (
    PromptImageValidationError,
)
from pulsara_agent.conversation_kernel.prompt_content import bind_prompt_images
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import FrozenPromptContent

from .context import Selection, Snapshot
from .results import Answer, Problem, notes, obj, text, unique
from .trees import (
    public_node,
    quote_text,
    render_tree,
    select_matches,
    validate_hierarchy,
)

if TYPE_CHECKING:
    from .runtime import Call


@asynccontextmanager
async def _working_bytes(call: Call, size: int):
    budget = call.runtime.code_mode
    if budget is not None and not await budget.retain_data(call.cell.cell_id, size):
        raise Problem("图片数据超过本 Cell 的可用容量。请缩小截图尺寸或分区读取。")
    try:
        yield
    finally:
        if budget is not None:
            await budget.release_data(call.cell.cell_id, size)


async def _freeze(call: Call, sample: Snapshot, reply: dict) -> None:
    validator = call.runtime.image_validator
    if not validator:
        raise Problem("当前宿主无法验证图片。请先尝试读取文本树。")
    encoded = reply.pop("pngBase64")
    frame = reply["frame"]
    # Native Base64, decoded immutable bytes and the validator's copy overlap.
    async with _working_bytes(call, len(encoded) + 2 * (len(encoded) // 4 * 3)):
        payload = base64.b64decode(encoded, validate=True)
        image = await validator.freeze_local_image(
            payload,
            deadline_monotonic=call.runtime.deadlines.deadline(
                KernelWatchdogOwner.NONTERMINAL_TOOL_INVOCATION
            ),
        )
        if image.media_type != "image/png" or (image.width, image.height) != (
            frame["width"],
            frame["height"],
        ):
            raise Problem("截图格式或尺寸不一致。请重新读取窗口。")
        sample.image = bind_prompt_images(FrozenPromptContent((image,))).parts[0]
        sample.frame = {
            "width": image.width,
            "height": image.height,
            "region": frame["region"],
        }


def _rgba(payload: bytes, box: tuple[int, int, int, int]) -> str:
    with Image.open(io.BytesIO(payload), formats=("PNG",)) as source:
        with source.crop(box) as region:
            return base64.b64encode(region.convert("RGBA").tobytes()).decode("ascii")


async def pixels(call: Call, observation_id: str, crop: dict | None = None) -> Answer:
    target = call.selected(window=True)
    image = call.cell.screenshot(observation_id).image
    x, y, w, h = 0, 0, image.width, image.height
    if crop:
        x, y, w, h = (crop[key] for key in ("x", "y", "width", "height"))
    if x < 0 or y < 0 or x + w > image.width or y + h > image.height:
        raise Problem(f"裁区超出 {image.width}×{image.height} 图片，未读取。")
    # Pillow inflates the native PNG even for a crop. The output also needs
    # the converted region, packed bytes and two Base64 representations.
    rgba = w * h * 4
    working = image.width * image.height * 4 + 2 * rgba + 2 * ((rgba + 2) // 3 * 4)
    async with _working_bytes(call, working):
        data = await asyncio.to_thread(
            _rgba, image.immutable_bytes, (x, y, x + w, y + h)
        )
    call.check()
    return Answer({"width": w, "height": h}, [obj({"rgbaBase64": data})], target)


def _node(call: Call, target: dict, row: dict) -> dict:
    window_id = call.inventory.window_id(target["instanceId"], row["window"])
    if (
        window_id is not None
        and "windowId" in target
        and window_id != target["windowId"]
    ):
        raise Problem("控件不属于选定窗口。请核对弹窗或重新选择窗口。")
    node = public_node(row, window_id=window_id)
    if window_id is not None and window_id == target.get("windowId"):
        del node["windowId"]
    return node


def _details(locator: dict) -> bool:
    within = locator.get("within")
    keys = {"identifier", "action", "nativeRole"}
    return bool(
        keys.intersection(locator)
        or (isinstance(within, dict) and keys.intersection(within))
    )


def _tree_options(options: dict, root: dict | None) -> dict:
    return {
        "details": options.get("details", False),
        "includeMenus": options.get("includeMenus", False),
        **{k: options[k] for k in ("maxDepth", "maxElements") if k in options},
        **({"root": root} if root else {}),
    }


async def read_sample(
    call: Call,
    target: dict,
    options: dict,
    *,
    previous: Snapshot | None = None,
) -> tuple[Snapshot, dict]:
    root = None
    if "root" in options:
        root = await element(call, target, options["root"])
    scope = _tree_options(options, root)
    observation_id = random_id("observation")
    data = call.inventory.targeted(target)
    data["observationId"] = observation_id
    if previous is not None:
        if previous.target != target:
            raise Problem("基线与目标不一致。请先重新观察。")
        data["previousObservationId"] = previous.observation_id
    if root:
        data["root"] = root
    capture = options.get("screenshot", False)
    if capture is not False and "windowId" not in target:
        raise Problem("只能截取明确选择的窗口。请先用 windows() 确认窗口。")
    read_tree = options.get("tree", "auto") is not False
    data["options"] = {
        **{k: v for k, v in scope.items() if k != "root"},
        "tree": read_tree,
        "screenshot": capture,
    }
    # Register before the request. The driver may already own native objects
    # if cancellation or capacity rejection wins the race with its response.
    sample = Snapshot(observation_id, target, None, False, scope)
    call.retain(sample)
    reply = await call.send("observe", data)
    # The backend reports traversal independently of missing attributes and
    # capture. Only the requested observation as a whole depends on all three.
    sample.complete = reply["complete"] and not reply.get("issues")
    reply["windows"] = [
        call.inventory.window(target["instanceId"], row)
        for row in reply.get("windows", ())
    ]
    if read_tree and reply.get("nodes"):
        rows = reply.pop("nodes")
        sample.nodes = [_node(call, target, row) for row in rows]
        validate_hierarchy(sample.nodes)
        sample.traversal_complete = reply["complete"]
        sample.partial_actions = frozenset(
            row["index"] for row in rows if row.get("actionsPartial")
        )
        sample.previous = {
            row["index"]: row["previousIndex"] for row in rows if "previousIndex" in row
        }
    elif read_tree:
        sample.complete = False
        if not reply.get("issues"):
            reply["issues"] = ["没有可读的控件树。可选择具体窗口并尝试截图。"]
    if capture is not False:
        if "pngBase64" in reply:
            try:
                await _freeze(call, sample, reply)
            except (
                ValueError,
                TimeoutError,
                PromptImageValidationError,
                Problem,
            ) as exc:
                reply.setdefault("issues", []).append(
                    f"截图验证失败，请缩小尺寸。{exc}"
                )
        if sample.image is None:
            sample.complete = False
            guidance = (
                "未取得窗口截图，可继续使用控件树。"
                if sample.nodes
                else "未取得窗口截图，请改用控件树或缩小截图尺寸。"
            )
            reply.setdefault("issues", []).insert(0, guidance)
            if not sample.nodes:
                facts = (
                    {"requiredGrant": reply["requiredGrant"]}
                    if "requiredGrant" in reply
                    else {}
                )
                raise Problem(" ".join(notes(reply)), meta=facts)
    call.check()
    return sample, reply


def _match_error(
    rows: list[dict], complete: bool, what: str, sample: Snapshot, issues: list[str]
) -> dict:
    suggestion = (
        "请用 computer.observe({includeMenus:true}) 核对控件名称和菜单入口，勿猜坐标。"
        if complete and not rows
        else "请缩小范围或补充名称、角色或 within 条件。"
    )
    if not complete:
        suggestion += " ".join(issues)
    return unique(rows, complete, what, suggestion, observationId=sample.observation_id)


def matches(
    call: Call,
    sample: Snapshot,
    locator: dict,
    issues: list[str],
    *,
    base: bool = False,
) -> tuple[list[dict], bool]:
    nodes = sample.nodes or []
    complete = sample.traversal_complete
    waiting = call.method == "waitFor" and not base
    within = locator.get("within")
    ancestor = None
    if within is not None:
        if isinstance(within, int) or "index" in within:
            ref = call.cell.reference(within)
            if base or ref["observationId"] == sample.observation_id:
                if ref["observationId"] != sample.observation_id:
                    raise Problem(
                        "within 与等待基线不属于同一次观察。请用该次观察的序号或语义条件。"
                    )
                ancestor = sample.node(ref["index"])["index"]
            else:
                candidates = [
                    i for i, old in sample.previous.items() if old == ref["index"]
                ]
                if len(candidates) != 1:
                    if waiting and not complete:
                        issues.append("本次未能确认原祖先控件。")
                        return [], False
                    raise Problem(
                        "无法在读取范围中确认 within 对应的原始控件。请重新观察或限定祖先。"
                    )
                ancestor = candidates[0]
        else:
            ancestors, known = select_matches(
                nodes, within, partial_actions=sample.partial_actions
            )
            if waiting and (len(ancestors) != 1 or not (complete and known)):
                issues.append("本次未能唯一定位祖先控件。")
                return [], False
            ancestor = _match_error(
                ancestors, complete and known, "祖先控件", sample, issues
            )["index"]
    match = {k: v for k, v in locator.items() if k != "within"}
    rows, known = select_matches(
        nodes, match, within_index=ancestor, partial_actions=sample.partial_actions
    )
    if not known:
        issues.append("部分控件缺少所查询属性，无法排除更多匹配。")
    return rows, complete and known


async def search(
    call: Call,
    target: dict,
    locator: dict,
    options: dict,
    *,
    previous: Snapshot | None = None,
) -> tuple[Snapshot, list[dict], bool, list[str]]:
    within = locator.get("within")
    if isinstance(within, int) or isinstance(within, dict) and "index" in within:
        ref = call.cell.reference(within)
        prior = call.cell.sample(ref["observationId"])
        if previous and previous is not prior:
            raise Problem("within 与变化基线不一致。请使用基线中的引用。")
        previous = prior
    if _details(locator):
        options = {**options, "details": True}
    sample, reply = await read_sample(call, target, options, previous=previous)
    issues = notes(reply)
    rows, complete = matches(call, sample, locator, issues)
    return sample, rows, complete, issues


async def element(call: Call, target: dict, value: int | dict) -> dict:
    if isinstance(value, int) or "index" in value:
        if call.cell.selection is None or call.cell.selection.target != target:
            raise Problem("元素引用只能用于原目标。新目标请使用 Locator。")
        return call.cell.reference(value)
    sample, rows, complete, issues = await search(call, target, value, {})
    match = _match_error(rows, complete, "控件", sample, issues)
    return {"observationId": sample.observation_id, "index": match["index"]}


async def find(call: Call, locator: dict, options: dict | None = None) -> Answer:
    target = call.selected()
    sample, rows, complete, issues = await search(call, target, locator, options or {})
    if options and options.get("unique"):
        _match_error(rows, complete, "控件", sample, issues)
    return Answer(
        {"complete": complete, "observationId": sample.observation_id},
        [obj({"matches": rows}), *map(text, issues)],
        target,
    )


async def element_at(call: Call, point: dict | list) -> Answer:
    target = call.selected(window=True)
    observation_id = random_id("observation")
    sample = Snapshot(observation_id, target, None, False, {})
    call.retain(sample)
    result = await call.send(
        "elementAt",
        {
            **call.inventory.targeted(target),
            "point": call.cell.point(point),
            "observationId": observation_id,
        },
    )
    node = _node(call, target, result["node"]) if result["node"] else None
    sample.nodes = [node] if node else []
    sample.complete = result["complete"]
    parts = [obj({"match": node}), *map(text, notes(result))]
    if result.get("receiverWindow"):
        receiver, hint = call.receiver_conflict(target, result["receiverWindow"])
        parts.extend((text(hint), obj(receiver)))
    return Answer(
        {"complete": result["complete"], "observationId": observation_id},
        parts,
        target,
    )


def _window_candidates(
    sample: Snapshot, rows: list[dict], focused: str | None, prior: Snapshot | None
) -> list[dict]:
    """Compare only same-target observations, never a session-wide discovery cache."""
    selected = sample.target.get("windowId")
    if selected and any(row["target"] == sample.target for row in rows):
        sample.visible_windows = frozenset(
            row["target"]["windowId"] for row in rows if row["visible"] is True
        )
    before = prior.visible_windows if prior and prior.target == sample.target else None
    candidates = []
    for row in rows:
        window = row["target"]["windowId"]
        parent = row["parentId"]
        if (
            window == selected
            or row["visible"] is False
            or row["minimized"] is True
            or row["onCurrentDesktop"] is False
            or (selected and parent and parent != selected and window != focused)
        ):
            continue
        # An additional visible window is worth inspecting even without
        # parent/focus information. Its appearance does not prove causation.
        if (
            row["modal"] is True
            or (selected and parent == selected)
            or (before is not None and row["visible"] is True and window not in before)
        ):
            candidates.append(row)
    return candidates


async def observe(
    call: Call, target: dict, options: dict, *, selecting: bool = False
) -> Answer:
    cell = call.cell
    owner = Selection(target) if selecting else cell.selection
    assert owner is not None
    tree = options.get("tree", "auto")
    # JS can inspect a silent sample. The next model call cannot reconstruct
    # its diff unless the model already received the complete baseline.
    previous = cell.baseline if not selecting and tree == "auto" else None
    sample, reply = await read_sample(call, target, options, previous=previous)
    if tree is not False and not sample.nodes and not sample.image and not selecting:
        raise Problem(
            "无法读取当前控件树。请核对目标或尝试窗口截图。" + " ".join(notes(reply))
        )

    focused = call.inventory.window_id(target["instanceId"], reply.get("focusedWindow"))
    index = reply.get("focusedIndex") if sample.nodes else None
    if index is not None:
        sample.node(index)
    meta = {
        "observationId": sample.observation_id,
        "complete": sample.complete,
        "focusedWindowId": focused,
        "focusedIndex": index,
    }
    if "requiredGrant" in reply:
        meta["requiredGrant"] = reply["requiredGrant"]
    parts: list[dict] = []
    if tree is False:
        mode = "omitted"
    elif not sample.nodes:
        mode = "unavailable"
    elif tree == "nodes":
        mode = "nodes"
        parts.extend(map(obj, sample.nodes))
    else:
        if not sample.complete or not previous or sample.options != previous.options:
            previous = None
        mode, body = render_tree(
            sample.nodes,
            details=sample.options["details"],
            base_nodes=previous.nodes if previous else None,
            previous=sample.previous,
        )
        if mode == "diff":
            meta["base"] = previous.observation_id
        parts.append(text(body))
    meta["tree"] = mode

    app = call.inventory.instances.resolve(target["instanceId"])["app"]
    location = quote_text(app["name"])
    info = call.inventory.window_info.get(target.get("windowId"), {})
    if "windowId" in target:
        kind = "模态窗口" if info.get("modal") else "窗口"
        location += f" {kind} {quote_text(info.get('title', ''))} {target['windowId']}"
        if info.get("parentId"):
            location += f" 父窗口={info['parentId']}"
    else:
        location += f" 应用范围 {target['instanceId']}"
    mode_text = f"tree={mode}" + (f" base={meta['base']}" if "base" in meta else "")
    focus_window = "本窗" if focused and focused == target.get("windowId") else focused
    focus_text = f"焦点窗口={focus_window or '未知'} 控件=" + (
        f"[{index}]" if index else "未知"
    )
    if sample.nodes and index is None and focused and focused == target.get("windowId"):
        focus_text += "（当前树未确认接收控件，输入文字或粘贴前请核对焦点）"
    heading = [
        location,
        f"{sample.observation_id} {mode_text} complete={str(sample.complete).lower()} {focus_text}",
    ]
    if sample.image:
        frame = sample.frame
        meta["frame"] = frame
        region = frame["region"]
        coordinates = ", ".join(str(region[k]) for k in ("x", "y", "width", "height"))
        heading.append(
            f"图片 {frame['width']}×{frame['height']} px，窗口局部 (x, y, width, height)=({coordinates}) "
            f"{info.get('unit') or '单位未知'}"
        )
    warnings = notes(reply)
    candidates = _window_candidates(sample, reply["windows"], focused, cell.current)
    if candidates:
        reason = (
            "另有模态窗口可能拦截输入。"
            if any(row["modal"] for row in candidates)
            else "同应用另有可见窗口或子窗口，可能是独立弹窗。"
        )
        warnings.insert(
            0,
            reason
            + "单窗观察可能不含其内容。重试前先核对下方候选，按需 select(part.value.target)。",
        )
        parts.extend(map(obj, candidates))
    if (
        focused
        and "windowId" in target
        and focused != target["windowId"]
        and not any(row["target"]["windowId"] == focused for row in candidates)
    ):
        warnings.insert(0, "焦点在同应用的其他窗口。输入前请核对 computer.windows()。")
    if not sample.complete and not warnings:
        warnings.append("只读取了部分范围。请缩小范围后再次确认。")
    if call.interference:
        warnings.insert(0, "检测到干扰：" + ", ".join(call.interference))
    if reminder := call.runtime.hold_reminder(cell.cell_id):
        warnings.insert(0, reminder)
    parts.insert(0, text("\n".join([*warnings, *heading])))
    if sample.image:
        parts.append(
            {
                "type": "image",
                "value": {"kind": "IMAGE_REF", "image_ref": sample.image.image_ref},
            }
        )

    def publish() -> None:
        if selecting:
            cell.samples.clear()
            cell.baseline = None
            cell.selection = call.runtime.selection = owner
            cell.confirmed = True
            cell.failed_select = False
        cell.install(sample, tree=bool(sample.nodes), image=bool(sample.image))
        cell.evidence.observe(
            owner.evidence,
            sample,
            parts,
            observation_id=sample.observation_id,
            tree=bool(sample.nodes),
            image_size=(sample.image.width, sample.image.height)
            if sample.image
            else None,
            base=meta.get("base"),
        )

    return Answer(meta, parts, target, sample.image, publish)
