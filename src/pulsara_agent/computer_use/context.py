"""Live authority and short references. Nothing here is replayed from history."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .evidence import CellEvidence, SelectionEvidence, VisibleObservation
from .results import Problem

if TYPE_CHECKING:
    from pulsara_agent.llm.input import LLMImagePart


@dataclass(slots=True, eq=False)
class Snapshot:
    observation_id: str
    target: dict
    nodes: list[dict] | None
    complete: bool
    options: dict
    traversal_complete: bool = False
    partial_actions: frozenset[int] = frozenset()
    previous: dict[int, int] = field(default_factory=dict)
    frame: dict | None = None
    image: LLMImagePart | None = None
    visible_windows: frozenset[str] | None = None

    def retained_bytes(self) -> int:
        # Use the same UTF-8 data measure as Code Mode. Immutable PNG bytes
        # survive the transfer, while native Base64 and RGBA buffers do not.
        data = (
            self.observation_id,
            self.target,
            self.nodes,
            self.options,
            self.previous,
            tuple(self.partial_actions),
            self.frame,
            tuple(self.visible_windows) if self.visible_windows is not None else None,
        )
        encoded = json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        return len(encoded.encode()) + (
            len(self.image.immutable_bytes) if self.image else 0
        )

    def node(self, index: int) -> dict:
        if (
            self.nodes
            and 1 <= index <= len(self.nodes)
            and self.nodes[index - 1]["index"] == index
        ):
            return self.nodes[index - 1]
        raise Problem(
            "该观察中没有此序号。请用 observe() 重新读取，或传入唯一的 Locator。"
        )


@dataclass(slots=True, eq=False)
class Selection:
    target: dict
    evidence: SelectionEvidence = field(default_factory=SelectionEvidence)


@dataclass(frozen=True, slots=True)
class ComputerInput:
    selection: Selection | None
    visible: VisibleObservation | None


@dataclass(slots=True, eq=False)
class Cell:
    cell_id: str
    cancelled: asyncio.Event
    selection: Selection | None
    evidence: CellEvidence
    confirmed: bool = False
    used_desktop: bool = False
    failed_select: bool = False
    current: Snapshot | None = None
    baseline: Snapshot | None = None
    tree: bool = False
    image: bool = False
    samples: dict[str, Snapshot] = field(default_factory=dict)
    retained_bytes: int = 0
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    revoked_by_user: bool = False
    order: asyncio.Lock = field(default_factory=asyncio.Lock)
    pairing: asyncio.Lock = field(default_factory=asyncio.Lock)

    def revoke(self, *, by_user: bool = False) -> None:
        if not self.revoked.is_set():
            self.revoked_by_user = by_user
            self.revoked.set()

    def install(self, sample: Snapshot, *, tree: bool, image: bool) -> None:
        self.current = sample
        self.samples[sample.observation_id] = sample
        self.tree, self.image = tree, image

    def sample(self, observation_id: str | None = None) -> Snapshot:
        sample = (
            self.current if observation_id is None else self.samples.get(observation_id)
        )
        if sample is None:
            raise Problem(
                "这次观察已不可用，未派发。请对已选目标重新 observe 后定位，使用像素时加 screenshot:true。"
                "跨 Cell 请原样返回新观察的完整 content，仅有 ID 或摘录不够。"
            )
        if not self.selection or sample.target != self.selection.target:
            raise Problem("观察与当前目标不符，未派发。请重新选择目标并使用新观察。")
        return sample

    def screenshot(self, observation_id: str | None = None) -> Snapshot:
        sample = self.sample(observation_id)
        if not sample.image:
            raise Problem(
                "该次观察没有截图，无法使用像素。可截屏时用 computer.observe({screenshot:true}) 重新定位。"
                "无法截屏时请核对控件或菜单，勿猜坐标。",
                meta={"observationId": sample.observation_id},
            )
        if observation_id is None and not self.image:
            raise Problem(
                "当前模型输入未确认对应截图，不能直接用 [x,y]。"
                "可用 computer.pixels(observationId, crop) 读取局部像素，核实位置后用 {pixel:[x,y],observationId}。",
                meta={"observationId": sample.observation_id},
            )
        return sample

    def reference(self, element: int | dict) -> dict:
        if isinstance(element, int):
            sample = self.sample()
            if not self.tree:
                raise Problem(
                    '当前没有可按序号使用的控件树。请用 computer.observe({tree:"full"}) 重新定位，或使用唯一的 Locator。'
                )
            index = element
        else:
            sample = self.sample(element["observationId"])
            index = element["index"]
        sample.node(index)
        return {"observationId": sample.observation_id, "index": index}

    def point(self, point: list | dict) -> dict:
        if isinstance(point, dict) and "normalized" in point:
            sample = self.sample(point.get("observationId"))
            if sample is not self.current or not (sample.nodes or sample.frame):
                raise Problem("缺少当前整窗几何依据。请对选定窗口重新 observe()。")
            return {
                "normalized": point["normalized"],
                "observationId": sample.observation_id,
            }
        if isinstance(point, list):
            sample, pixel = self.screenshot(), point
        else:
            sample, pixel = self.screenshot(point["observationId"]), point["pixel"]
        if sample is not self.current:
            raise Problem("此截图已被新观察替换。请根据当前窗口的新截图定位。")
        frame = sample.frame
        if not frame:
            raise Problem("无法核实截图与窗口的映射。请重新截图并定位。")
        if not (0 <= pixel[0] < frame["width"] and 0 <= pixel[1] < frame["height"]):
            raise Problem(
                f"像素超出图片 {frame['width']}×{frame['height']}。请在图内重新定位。"
            )
        return {"pixel": pixel, "observationId": sample.observation_id}
