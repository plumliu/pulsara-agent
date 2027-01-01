"""Live ROOT desktop owner.

Code Mode owns scheduling, script delivery and teardown. Only an accepted
selection can change the implicit target. The interactive host alone can
issue physical input, arbitrate sessions or clear a native hold.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from jsonschema import ValidationError

from pulsara_agent.conversation_kernel.execution_watchdogs import (
    KernelExecutionDeadlineFactory,
)
from pulsara_agent.conversation_kernel.tool_contracts import (
    KernelToolInvocationContext,
    KernelToolResult,
)
from pulsara_agent.identity import random_id

from .backend import ComputerHost
from .context import Cell, ComputerInput, Selection, Snapshot
from .evidence import CellEvidence
from .features import USER_TAKEOVER
from .inventory import Inventory
from .results import Answer, IncompleteRead, Problem, text
from .schema import READ_ONLY_METHODS, validate_call
from .trees import quote_text

if TYPE_CHECKING:
    from pulsara_agent.code_mode.host import CodeModeHost
    from pulsara_agent.conversation_kernel.image_validation import (
        HostPromptImageValidator,
    )

_RELEASE = frozenset({"up", "releaseAll"})
_UNCONDITIONAL = _RELEASE | {"status", "handoff"}
_OFFLINE = "桌面连接不可用。请检查 Pulsara 桌面控制与 computer.status()。"
_STALE = "调用所依据的目标已更换或失效。请在新的 Cell 中重新 select()，核对目标再继续。"


class ComputerRuntime:
    tool_names = frozenset({"computer"})

    def __init__(
        self,
        *,
        session_id: str,
        host: ComputerHost | None = None,
        image_validator: HostPromptImageValidator | None = None,
        code_mode: CodeModeHost | None = None,
        deadline_factory: KernelExecutionDeadlineFactory | None = None,
        root_active: Callable[[], bool] = lambda: False,
    ):
        self.session_id = session_id
        self.host = host
        self.image_validator = image_validator
        self.deadlines = deadline_factory or KernelExecutionDeadlineFactory()
        self.code_mode = code_mode
        self.inventory = Inventory()
        self.selection: Selection | None = None
        self.held: list[dict] = []
        self._cells: dict[str, Cell] = {}
        self._native_samples: set[str] = set()
        self._last_call: tuple[str, str] | None = None
        self._hold_calls: dict[str, str] = {}
        self._pending_input: tuple[str, str] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._closed = False
        self._turn_interrupted = False
        self._root_active = root_active
        self._desktop_active = False
        # Serializes changes of implicit target with dispatch for this session.
        # Read-only waits, handoff, stop and physical release never acquire it.
        self._dispatch = asyncio.Lock()

    def report_idle_if_settled(self) -> None:
        # A model call, plan continuation or an outstanding desktop Cell can
        # still continue the task. Unrelated background Cells do not keep it alive.
        if not self._desktop_active or self._root_active():
            return
        if any(cell.used_desktop for cell in self._cells.values()):
            return
        self._desktop_active = False
        if self.host is not None:
            self.host.desktop_idle(self.session_id)

    def human_turn_started(self) -> None:
        # A Cell launched after the stop may still be waiting to make its
        # first call. Retire it before Electron can resume this session.
        if self._turn_interrupted:
            for cell in self._cells.values():
                cell.revoke(by_user=True)
            self._turn_interrupted = False
        if self.host is not None and not self._closed:
            self.host.human_turn_started(self.session_id)

    def freeze_input(self, items, compiled, epoch_nonce):
        selection = self.selection
        visible = (
            selection.evidence.visible(items, compiled, epoch_nonce)
            if selection
            else None
        )
        return ComputerInput(selection, visible)

    def cell_started(
        self, cell_id: str, snapshot: object, cancelled: asyncio.Event
    ) -> None:
        frozen = getattr(snapshot, "computer_input", None)
        captured = frozen.selection if frozen else None
        cell = Cell(
            cell_id,
            cancelled,
            captured,
            CellEvidence(getattr(snapshot, "hook_epoch_nonce", None)),
        )
        visible = frozen.visible if frozen else None
        if (
            captured is self.selection
            and captured
            and visible
            and visible.owner is captured.evidence
        ):
            cell.confirmed = True
            if visible.tree and visible.snapshot.complete:
                cell.baseline = visible.snapshot
            cell.install(visible.snapshot, tree=visible.tree, image=visible.image)
        self._cells[cell_id] = cell

    def has_current_selection(self, cell_id: str) -> bool:
        cell = self._cells.get(cell_id)
        return bool(
            cell
            and self.selection
            and cell.selection is self.selection
            and not cell.revoked.is_set()
        )

    def capture_output(self, cell_id: str, record: Mapping[str, object]):
        if self.has_current_selection(cell_id):
            return self._cells[cell_id].evidence.capture_output(record)
        return None

    def select_failed(self, cell_id: str) -> None:
        if cell := self._cells.get(cell_id):
            cell.failed_select = True

    def hold_reminder(self, cell_id: str) -> str | None:
        if not self.held:
            return None
        details = []
        for item in self.held:
            target = item["target"]
            key = item.get("key") or item.get("button")
            destination = target.get("windowId") or target["instanceId"]
            state = "可能仍按住" if item["uncertain"] else "仍按住"
            details.append(f"{destination} {item['route']} {state} {key}")
        return (
            "桌面输入提醒："
            + "，".join(details)
            + "。请用 computer.up(...) 或 computer.releaseAll() 释放。"
        )

    def _on_stop(self, session_id: str | None, reason: str) -> None:
        if session_id is None or session_id == self.session_id:
            self.stop(by_user=reason in {"takeover", "handoff"})
            if reason == "disconnected":
                self.inventory = Inventory()
                self._native_samples.clear()

    def stop(self, *, by_user: bool = False) -> tuple[tuple[str, str], ...]:
        if by_user:
            self._turn_interrupted = True
        self.selection = None
        for cell in self._cells.values():
            cell.revoke(by_user=by_user)
        # Only a subsequent report from the original host can prove release.
        self.held = [{**item, "uncertain": True} for item in self.held]
        # The next ROOT can acquire input before the stop worker gets to run.
        # A concurrent status read can legitimately report no holds before
        # the current key or mouse down reaches the desktop.
        origins = self._hold_calls.copy()
        if self._pending_input:
            cell_id, call_id = self._pending_input
            origins[cell_id] = call_id
        return tuple(reversed(origins.items()))

    def _receive_held(self, reply: dict) -> None:
        if "held" in reply:
            self.held = reply["held"]
            if not self.held:
                self._hold_calls.clear()

    async def _cleanup(
        self, method: str, data: dict, origin: tuple[str, str] | None = None
    ) -> bool:
        origin = origin or self._last_call
        if self.host is None or not origin:
            return True
        try:
            reply = await self.host.request(
                session_id=self.session_id,
                cell_id=origin[0],
                call_id=origin[1],
                method=method,
                data=data,
            )
            self._receive_held(reply)
            return reply.get("ok") is True
        except (ConnectionError, OSError, ValueError, RuntimeError):
            self._on_stop(self.session_id, "disconnected")
            return False

    async def _release_cell(self, cell_id: str, call_id: str) -> None:
        if await self._cleanup("releaseAll", {"onlyCell": True}, (cell_id, call_id)):
            self._hold_calls.pop(cell_id, None)

    async def release_stopped(self, origins: tuple[tuple[str, str], ...]) -> None:
        for cell_id, call_id in origins:
            await self._release_cell(cell_id, call_id)
        await self._prune()

    async def compacted(self) -> str | None:
        had_input = bool(self.held or self._hold_calls)
        # The adopted context can read the actual target to confirm it again.
        # Prior Cells and evidence cannot grant authority in the successor.
        if self.selection:
            self.selection = Selection(self.selection.target)
        for cell in self._cells.values():
            cell.revoke()
        await self._cleanup("releaseAll", {})
        await self._prune()
        if had_input:
            return (
                self.hold_reminder("")
                or "上下文压缩时已释放桌面输入，请重新观察并确认目标。"
            )
        return None

    async def _prune(self) -> None:
        if not self._native_samples:
            return
        retained = {key for cell in self._cells.values() for key in cell.samples}
        if self.selection:
            retained.update(
                sample.observation_id for sample in self.selection.evidence.retained()
            )
        expired = self._native_samples.difference(retained)
        if expired:
            self._native_samples.difference_update(expired)
            await self._cleanup("forget", {"observationIds": sorted(expired)})

    async def cell_finished(self, cell_id: str, *, success: bool) -> str | None:
        cell = self._cells.pop(cell_id, None)
        self.report_idle_if_settled()
        if cell and cell.retained_bytes and self.code_mode:
            await self.code_mode.release_data(cell_id, cell.retained_bytes)
        if not success and (call_id := self._hold_calls.get(cell_id)):
            await self._release_cell(cell_id, call_id)
        await self._prune()
        return self.hold_reminder(cell_id)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop()
        try:
            await self._cleanup("closeSession", {})
        finally:
            if self._unsubscribe:
                self._unsubscribe()
            self._cells.clear()
            self._native_samples.clear()
            self.inventory = Inventory()

    async def invoke(
        self,
        *,
        arguments: Mapping[str, object],
        invocation_context: KernelToolInvocationContext,
    ) -> KernelToolResult:
        cell = self._cells.get(invocation_context.code_cell_id)
        if (
            self._closed
            or cell is None
            or invocation_context.session_id != self.session_id
        ):
            return Problem("需要当前 ROOT 会话的有效 Code Mode Cell。").result()
        try:
            method, args = validate_call(dict(arguments))
        except ValidationError as exc:
            if arguments.get("method") == "select":
                self.select_failed(cell.cell_id)
            return Problem(f"{exc.json_path}: {exc.message}").result()

        from .operations import execute

        call = Call(self, cell, invocation_context.tool_call_id, method)
        # Pair explicit releases with down independently of ordinary reads
        # and writes so a wait cannot keep a key pressed.
        # Handoff has its own stop path in the controlling desktop.
        ordered = method not in _RELEASE and method != "handoff"
        if ordered:
            await cell.order.acquire()
        pairing = False
        dispatched = False
        finished = False
        accepted = False

        def finish() -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            if not accepted and method == "select":
                self.select_failed(cell.cell_id)
            if dispatched:
                self._dispatch.release()
            if pairing:
                cell.pairing.release()
            if ordered:
                cell.order.release()

        async def publish() -> None:
            nonlocal accepted
            if (
                not finished
                and not cell.revoked.is_set()
                and cell.selection is self.selection
            ):
                if answer.publish:
                    answer.publish()
                accepted = True
                if method == "select":
                    # Old explicit refs cannot cross a selection. The old
                    # snapshots may still be needed by other active Cells.
                    released = cell.retained_bytes - call.retained_bytes
                    cell.retained_bytes = call.retained_bytes
                    if released and self.code_mode:
                        await self.code_mode.release_data(cell.cell_id, released)
                    await self._prune()

        try:
            if method not in READ_ONLY_METHODS and method not in _UNCONDITIONAL:
                await self._dispatch.acquire()
                dispatched = True
            if method == "down" or method in _RELEASE:
                await cell.pairing.acquire()
                pairing = True
            call.check()
            try:
                try:
                    answer = await execute(call, args)
                except Problem as exc:
                    # Ambiguity errors can expose candidates with a usable Ref.
                    await call.keep_result(exc.answer)
                    raise
                await call.keep_result(answer)
            finally:
                await call.forget_temporary()
            call.enrich(answer)
            if answer.publish:
                return answer.result(
                    acceptance_succeeded=publish, acceptance_finished=finish
                )
            finish()
            return answer.result()
        except Problem as exc:
            finish()
            call.enrich(exc.answer)
            return exc.result()
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            finish()
            # Do not echo malformed native data, in particular fields belonging
            # to a protected text element, into the model or diagnostics.
            failure = Problem(
                f"桌面返回的数据无法核实（{type(exc).__name__}）。请检查当前状态，勿自动重试。"
            )
            call.enrich(failure.answer)
            return failure.result()
        except BaseException:
            finish()
            raise


class Call:
    """One live kernel call, including all reads needed to resolve its arguments."""

    def __init__(self, runtime: ComputerRuntime, cell: Cell, call_id: str, method: str):
        self.runtime = runtime
        self.inventory = runtime.inventory
        self.cell = cell
        self.call_id = call_id
        self.method = method
        self.interference: list[str] = []
        self.effect: dict | None = None
        self.system_dialog = False
        self.target: dict | None = None
        self._temporary: set[str] = set()
        self.retained_bytes = 0

    def check(self) -> None:
        if (
            self.cell.revoked_by_user
            and self.method not in _RELEASE
            and self.method != "status"
        ):
            self.interference.append("user")
            raise Problem(USER_TAKEOVER, cancelled=True)
        if self.method in _UNCONDITIONAL:
            return
        if self.cell.cancelled.is_set() or self.cell.revoked.is_set():
            raise Problem(
                "桌面操作已停止。请核实已发生的效果与输入释放情况。", cancelled=True
            )
        if self.cell.selection is not self.runtime.selection:
            raise Problem(_STALE)

    def selected(self, *, window: bool = False) -> dict:
        self.check()
        if not self.cell.selection:
            raise Problem("还没有桌面目标。请先 computer.select(...)。")
        if self.method != "observe" and self.cell.failed_select:
            raise Problem(
                "上次 select 未成功，未派发。请在本 Cell 显式用 computer.select(...) 重新选择目标。"
            )
        if self.method != "observe" and not self.cell.confirmed:
            raise Problem(
                "未派发。仍选中原目标，但本 Cell 缺少可复用的完整观察。"
                "请原样 return (await computer.observe()).content，下一 Cell 核对后可直接操作，无需重选。"
                "仅传 ID 或摘录不够。需要窗口像素时加 screenshot:true。"
            )
        target = self.cell.selection.target
        if window and "windowId" not in target:
            raise Problem("此操作需要具体窗口。请用 windows() 查找并用 windowId 选择。")
        self.target = target
        return target

    def receiver_conflict(
        self, target: dict, row: dict, *, focus: bool = False
    ) -> tuple[dict, str]:
        receiver = self.inventory.window(target["instanceId"], row)
        if receiver["target"]["windowId"] == target.get("windowId"):
            raise ValueError("Conflicting receiver must be another window")
        relation = "焦点位于" if focus else "命中"
        kind = "模态窗口" if receiver["modal"] else "窗口"
        return receiver, (
            f"{relation}同应用的{kind} {quote_text(receiver['title'])} "
            f"{receiver['target']['windowId']}。核对后可用 computer.select({{windowId}}) 单独选择。"
        )

    def enrich(self, answer: Answer) -> None:
        def add_hint(hint: str) -> None:
            if answer.content and answer.content[0]["type"] == "text":
                answer.content[0]["value"] += "\n" + hint
            else:
                answer.content.append(text(hint))

        if self.method == "paste" and self.effect:
            clipboard = self.effect.get("clipboard")
            if clipboard == "changedExternally":
                add_hint("剪贴板已变更，已保留新内容。")
            elif clipboard == "unknown":
                add_hint("无法确认原剪贴板是否已恢复。")
            elif clipboard == "replaced":
                add_hint("原剪贴板未恢复。")
        if self.system_dialog:
            answer.meta["systemDialog"] = True
            add_hint(
                "检测到系统提示窗口，可能需要用户确认。若操作停滞，请交接用户核对，勿重复提交。"
            )
        if self.runtime.held:
            answer.meta["held"] = self.runtime.held
        if self.interference:
            answer.meta["interference"] = list(dict.fromkeys(self.interference))
        if self.effect:
            answer.meta["effect"] = self.effect
        if answer.target is None and self.target is not None:
            answer.target = self.target

    async def _cancel_when_stopped(self, event: asyncio.Event) -> None:
        tasks = [
            asyncio.create_task(signal.wait())
            for signal in (self.cell.cancelled, self.cell.revoked)
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            event.set()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self, delay: float) -> None:
        event = asyncio.Event()
        watch = asyncio.create_task(self._cancel_when_stopped(event))
        try:
            try:
                await asyncio.wait_for(event.wait(), timeout=delay)
            except TimeoutError:
                pass
            self.check()
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    async def send_input(self, data: dict) -> dict:
        # _dispatch allows exactly one new physical input at a time. Temporary
        # presses (e.g. a drag or chord) can also leave an uncertain key-up.
        owner = self.runtime
        if "window" in data:
            # The actual receiver may be a new window, absent at selection time.
            data["observationId"] = random_id("observation")
        owner._pending_input = self.cell.cell_id, self.call_id
        try:
            return await self.send(self.method, data)
        finally:
            owner._pending_input = None
            if owner.held and (
                self.method == "down" or any(item["uncertain"] for item in owner.held)
            ):
                owner._hold_calls[self.cell.cell_id] = self.call_id

    async def send(
        self, method: str, data: dict, *, multi_instance: bool = False
    ) -> dict:
        self.check()
        owner = self.runtime
        if owner.host is None:
            if method == "status":
                return {}
            raise Problem(_OFFLINE)
        cancel = None
        watch = None
        if method not in _UNCONDITIONAL:
            cancel = asyncio.Event()
            watch = asyncio.create_task(self._cancel_when_stopped(cancel))
        try:
            if owner._unsubscribe is None:
                owner._unsubscribe = owner.host.subscribe_stop(owner._on_stop)
            owner._last_call = self.cell.cell_id, self.call_id
            if method not in {"status", "releaseAll", "up", "forget", "closeSession"}:
                self.cell.used_desktop = owner._desktop_active = True
            reply = await owner.host.request(
                session_id=owner.session_id,
                cell_id=self.cell.cell_id,
                call_id=self.call_id,
                method=method,
                data=data,
                cancel=cancel,
                budget=owner.code_mode,
            )
        except (ConnectionError, OSError) as exc:
            owner._on_stop(owner.session_id, "disconnected")
            if method == "status":
                return {}
            if method not in READ_ONLY_METHODS:
                self.effect = {
                    "dispatch": "unknown",
                    "via": "control",
                    "foregroundChanged": None,
                    "pointerMoved": None,
                }
            raise Problem(
                "桌面连接中断。派发及释放情况无法确认，请检查目标，勿自动重试。"
            ) from exc
        finally:
            if watch:
                watch.cancel()
                await asyncio.gather(watch, return_exceptions=True)

        owner._receive_held(reply)
        self.system_dialog = reply.get("systemDialog") is True
        self.interference.extend(reply.get("interference", ()))
        if "effect" in reply:
            self.effect = reply["effect"]
        if reply.get("ok") is not True:
            error = reply["error"]
            code = error["code"]
            message = error["message"]
            if code in {"locked", "disconnected", "revoked", "handoff"}:
                owner._on_stop(owner.session_id, code)
            elif code == "interference" and "user" in self.interference:
                # A Cell first contacting an already-paused desktop missed
                # the original stop. It cannot retry across a human turn.
                if not self.cell.revoked.is_set():
                    owner.stop(by_user=True)
            elif (
                code == "stale_target"
                and owner.selection
                and (
                    data.get("target") == owner.selection.target
                    or (
                        method == "windows"
                        and data.get("instance")
                        == self.inventory.instances.resolve(
                            owner.selection.target["instanceId"]
                        )
                    )
                )
            ):
                owner.stop()
                message += " 当前选择已失效。请在新 Cell 用 computer.windows(app) 核对后重新选择。"
            if method == "status" and code in {"disconnected", "unavailable"}:
                return {}
            # Transient read gaps can be isolated by listings and waits. Never
            # consume a stop, a permission failure or a lost selected target.
            if (
                method in {"apps", "windows", "observe"}
                and not reply.get("requiredGrant")
                and not self.cell.revoked.is_set()
                and (
                    code
                    in {
                        "incomplete",
                        "native_error",
                        "unavailable",
                        "stale_observation",
                    }
                    or (multi_instance and code == "stale_target")
                )
            ):
                self.check()
                raise IncompleteRead(message)
            if reply.get("requiredGrant") == "capture":
                message += " 控件树和菜单无法定位时，请用户在 Pulsara 设置 → 通用 → 系统权限中启用屏幕录制，勿猜坐标。"
            elif reply.get("requiredGrant") == "accessibility":
                message += " 请用户在 Pulsara 设置 → 通用 → 系统权限中启用辅助功能。"
            if code == "cancelled" and self.cell.revoked_by_user:
                self.interference.append("user")
                message = f"{USER_TAKEOVER}{message}"
            if self.effect:
                dispatch = self.effect.get("dispatch")
                detail = {
                    "partial": "动作只派发了一部分",
                    "unknown": "动作可能已发生",
                    "sent": "动作已派发，效果未核实",
                }.get(dispatch)
                if detail:
                    message = f"{detail}，勿重发，先核实目标和输入状态。{message}"
                elif dispatch == "none" and code in {"obstructed", "wrong_focus"}:
                    message = f"未派发输入。{message}"
            facts = {
                key: reply[key] for key in ("requiredGrant", "complete") if key in reply
            }
            candidates = []
            if code in {"obstructed", "wrong_focus"} and reply.get("receiverWindow"):
                receiver, hint = self.receiver_conflict(
                    data["target"], reply["receiverWindow"], focus=code == "wrong_focus"
                )
                candidates.append(receiver)
                message += " " + hint
            raise Problem(
                message,
                candidates=candidates,
                meta=facts,
                cancelled=code == "cancelled",
            )
        if method in READ_ONLY_METHODS or method == "observe":
            self.check()
        if method == "status" and (
            reply.get("connected") is False
            or reply.get("locked") is True
            or reply.get("control") == "user"
        ):
            owner.stop(by_user=reply.get("control") == "user")
        if self.effect and self.effect.get("dispatch") in {"partial", "unknown"}:
            raise Problem("动作仅部分派发或结果未知。勿重发，先核实目标和输入状态。")
        return reply

    def retain(self, sample: Snapshot) -> None:
        self.runtime._native_samples.add(sample.observation_id)
        self.cell.samples[sample.observation_id] = sample
        self._temporary.add(sample.observation_id)

    async def keep_result(self, answer: Answer) -> None:
        observation_id = answer.meta.get("observationId")
        if observation_id not in self._temporary:
            return
        if budget := self.runtime.code_mode:
            size = self.cell.samples[observation_id].retained_bytes()
            if not await budget.retain_data(self.cell.cell_id, size):
                raise Problem(
                    "本 Cell 可用容量不足以保留观察。请缩小图片或子树，或在新 Cell 中重新观察。"
                )
            self.retained_bytes = size
            self.cell.retained_bytes += size
        self._temporary.remove(observation_id)

    async def forget_temporary(self) -> None:
        # Locator resolution and intermediate waits never export their IDs.
        # A long-running script can discard those trees after every call.
        if self._temporary:
            await self.discard(*self._temporary)

    async def discard(self, *ids: str) -> None:
        for observation_id in ids:
            self.cell.samples.pop(observation_id, None)
            self._temporary.discard(observation_id)
        expired = self.runtime._native_samples.intersection(ids)
        if expired:
            self.runtime._native_samples.difference_update(expired)
            await self.runtime._cleanup(
                "forget",
                {"observationIds": sorted(expired)},
                (self.cell.cell_id, self.call_id),
            )
