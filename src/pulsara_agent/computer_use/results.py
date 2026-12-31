"""Computer responses enter the same acceptance path as every Code Mode call."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pulsara_agent.conversation_kernel.content_parts import ResultPart
from pulsara_agent.conversation_kernel.tool_contracts import KernelToolResult
from pulsara_agent.ports.tool_execution import ToolBusinessValue

if TYPE_CHECKING:
    from pulsara_agent.llm.input import LLMImagePart


def text(value: str) -> dict:
    return {"type": "text", "value": value}


def obj(value: dict) -> dict:
    return {"type": "object", "value": value}


def notes(reply: dict) -> list[str]:
    return list(dict.fromkeys([*reply.get("issues", ()), *reply.get("warnings", ())]))


@dataclass(slots=True)
class Answer:
    meta: dict = field(default_factory=dict)
    content: list[dict] = field(default_factory=list)
    target: dict | None = None
    image: LLMImagePart | None = None
    publish: Callable[[], None] | None = None

    def result(self, state: str = "SUCCESS", **callbacks) -> KernelToolResult:
        fields = {"meta": self.meta}
        if self.target is not None:
            fields["target"] = self.target
        return KernelToolResult(
            state=state,
            content=ToolBusinessValue(
                fields, tuple(ResultPart(p["type"], p["value"]) for p in self.content)
            ),
            pending_images=(self.image,) if self.image is not None else (),
            **callbacks,
        )


class Problem(Exception):
    """The first part must stand on its own in an uncaught ToolError."""

    def __init__(
        self,
        message: str,
        *,
        candidates=(),
        meta: dict | None = None,
        target: dict | None = None,
        cancelled: bool = False,
    ):
        super().__init__(message)
        self.answer = Answer(
            meta or {}, [text(message), *(obj(row) for row in candidates)], target
        )
        self.state = "CANCELLED" if cancelled else "APPLICATION_ERROR"

    def result(self) -> KernelToolResult:
        return self.answer.result(self.state)


class IncompleteRead(Problem):
    """A live target could not be sampled. Only a read may be repeated."""


def unique(rows: list[dict], complete: bool, what: str, next_step: str, **meta) -> dict:
    if len(rows) > 1:
        reason = f"匹配到 {len(rows)} 个{what}"
    elif not complete:
        reason = f"{what}列表不完整，无法确认唯一匹配"
    elif not rows:
        reason = f"未找到{what}"
    else:
        return rows[0]
    failure = IncompleteRead if not complete and len(rows) < 2 else Problem
    raise failure(
        f"{reason}，未执行。{next_step}",
        candidates=rows,
        meta={"complete": complete, **meta},
    )
