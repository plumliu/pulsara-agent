"""HostSession-owned, process-local cells and bounded Node sidecar transport.

The owner holds no business scheduler or Work/result database. Every guest tool
submission calls the kernel's shared executor with the admitted exec snapshot.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Awaitable, Callable, Mapping
from types import MappingProxyType

from pulsara_agent.computer_use.schema import COMPUTER_METHODS
from pulsara_agent.identity import random_id, require_id
from pulsara_agent.primitives.name_suggestion import suggest_name

from .contracts import (
    CELL_MAX_YIELD_MS,
    MANAGE_CELL_DEFAULT_YIELD_MS,
    CellParticipationReference,
    CellState,
    CodeModeError,
    CodeModeInvocation,
    CodeModeInvoke,
    CodeModeLimits,
    CodeModeOutputLease,
    CodeModePrepareBatch,
    CodeModeToolResult,
    CodeModeCellSnapshot,
    ComputerOutput,
    ComputerOwner,
)
from .json_values import check_json
from .output import project_output_record
from .targets import cell_target

_TERMINAL = frozenset({"completed", "failed", "terminated"})
_QUIET_WAIT_HINT = (
    "\n若桌面任务持续无进展，先检查进程是否在等输入，并用 computer.status() "
    "检查系统提示窗口，再决定是否停止进程。"
)


def _json(value: object) -> str:
    """Typed JSON bridge, never guess JSON from a TEXT business value."""

    try:
        check_json(value)
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        try:
            encoded.encode("utf-8")
        except UnicodeEncodeError:
            # JSON escapes preserve ECMAScript lone surrogates without inventing
            # replacement characters or putting invalid UTF-8 into canonical I/O.
            return json.dumps(
                value, ensure_ascii=True, allow_nan=False, separators=(",", ":")
            )
        return encoded
    except (RecursionError, ValueError) as error:
        raise CodeModeError(
            "invalid_json", "Bridge value is cyclic or cannot be encoded as JSON"
        ) from error


def _bytes(value: object) -> int:
    return len(_json(value).encode("utf-8")) + 1


@dataclass(slots=True)
class _Output:
    value: Mapping[str, object] | None
    charge: int = 0
    result: CodeModeToolResult | None = None
    sequence: int | None = None
    tool_name: str | None = None
    record_sequence: int = 0
    computer_output: ComputerOutput | None = None
    quiet_wait_hint: bool = False


@dataclass(slots=True)
class _Pending:
    request_id: str
    sequence: int | None
    tool_name: str | None
    charge: int
    task: asyncio.Task[None] | None = None
    delivered: bool = False
    handshake: asyncio.Future[None] | None = None
    invocation: CodeModeInvocation | None = None


@dataclass(slots=True)
class _Cell:
    cell_id: str
    turn_id: str
    source_exec_attempt_id: str
    snapshot: object
    tool_catalog: Mapping[str, object]
    invoke: CodeModeInvoke
    prepare_batch: CodeModePrepareBatch
    admitted: asyncio.Future[None]
    state: CellState = "queued"
    error: Mapping[str, object] | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    vm_released: asyncio.Event = field(default_factory=asyncio.Event)
    delivery_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    output: deque[_Output] = field(default_factory=deque)
    launch_output: Callable[[CodeModeOutputLease], None] | None = None
    launch_charge: int = 0
    pending: dict[str, _Pending] = field(default_factory=dict)
    preparations: dict[str, tuple[list[Mapping[str, object]], Mapping[str, object]]] = (
        field(default_factory=dict)
    )
    agent_message_cursors: dict[str, int] = field(default_factory=dict)
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    terminal_event: asyncio.Event = field(default_factory=asyncio.Event)
    reservations: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
    output_lease: CodeModeOutputLease | None = None
    next_output_sequence: int = 0
    output_borrowing: bool = False
    output_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    explicitly_stopped: bool = False
    output_delivery_rejected: bool = False
    discarded_output_charge: int = 0
    diagnostic_output: _Output | None = None
    participants: dict[tuple[str, str | None], int] = field(default_factory=dict)
    participation_pending: dict[tuple[str, str | None], int] | None = None
    participation_task: asyncio.Task[None] | None = None
    participation_incomplete: bool = False
    collecting: bool = False
    computer: ComputerOwner | None = None
    computer_finish: asyncio.Task[None] | None = None
    computer_success: bool | None = None
    shown_reminder: str | None = None
    sent_method: str | None = None
    quiet_wait: Mapping[str, object] | None = None

    def note_result(self, call: CodeModeInvocation, result: CodeModeToolResult) -> None:
        # Only settled tool facts, never names or effects inferred from a script.
        if self.computer is None or call.tool_name not in {
            "computer",
            "manage_process",
        }:
            return
        if call.tool_name == "manage_process":
            self.quiet_wait = None
        if result.state != "SUCCESS" or not result.has_result:
            return
        match call.tool_name, result.value:
            case "computer", {"meta": {"effect": {"dispatch": "sent"}}}:
                method = call.arguments.get("method")
                if isinstance(method, str) and method in COMPUTER_METHODS:
                    self.sent_method = method
            case "manage_process", {
                "meta": {"process_status": "RUNNING"},
                "content": [],
            } as value:
                if (
                    call.arguments.get("action") == "wait"
                    and call.arguments.get("timeout_seconds") != 0
                    and self.computer.has_current_selection(self.cell_id)
                ):
                    self.quiet_wait = value

    @property
    def pending_calls(self) -> int:
        return sum(item.sequence is not None for item in self.pending.values())


class CodeModeHost:
    def __init__(
        self,
        *,
        limits: CodeModeLimits | None = None,
        node_executable: Path | None = None,
    ) -> None:
        self.limits = limits or CodeModeLimits()
        package = Path(__file__).resolve().parent
        self._script = package / "node/sidecar.mjs"
        self._node = node_executable or package.parent / "_vendor/code_mode/node"
        self._cells: dict[str, _Cell] = {}
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._stderr_reader: asyncio.Task[None] | None = None
        self._startup = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._configured: asyncio.Future[None] | None = None
        self._closed = False
        self._sidecar_failure: str | None = None
        self._output_ready: Callable[[], None] | None = None
        self._output_preparer = None
        self._output_quoter = None
        self._computer: ComputerOwner | None = None
        self._save_outcome: Callable[[str, CellState, str | None], Awaitable[None]] | None = None

    def set_outcome_saver(
        self, save: Callable[[str, CellState, str | None], Awaitable[None]],
    ) -> None:
        self._save_outcome = save

    def set_output_preparer(self, prepare, *, quote=None) -> None:
        self._output_preparer = prepare
        self._output_quoter = quote

    def set_computer_owner(self, owner: ComputerOwner) -> None:
        self._computer = owner

    def owns_invocation(self, invocation: CodeModeInvocation) -> bool:
        cell = self._cells.get(invocation.cell_id)
        return (
            cell is not None
            and cell.snapshot is invocation.snapshot
            and cell.cancelled is invocation.cancelled
            and cell.source_exec_attempt_id == invocation.source_exec_attempt_id
            and any(
                pending.invocation is invocation for pending in cell.pending.values()
            )
        )

    def set_output_ready_callback(self, callback: Callable[[], None]) -> None:
        self._output_ready = callback
        if self.pending_output_cells():
            self._wake_output()

    def _wake_output(self) -> None:
        if self._output_ready is not None:
            self._output_ready()

    def _append_output(self, cell: _Cell, output: _Output) -> None:
        cell.next_output_sequence += 1
        output.record_sequence = cell.next_output_sequence
        cell.output.append(output)
        cell.changed.set()
        self._wake_output()

    def _guest_output(
        self, cell: _Cell, record: Mapping[str, object], charge: int
    ) -> _Output:
        output = _Output(record, charge)
        if cell.computer is not None:
            try:
                output.computer_output = cell.computer.capture_output(
                    cell.cell_id, record
                )
                if (
                    cell.quiet_wait is not None
                    and any(arg.get("value") == cell.quiet_wait for arg in record["values"])
                    and cell.computer.has_current_selection(cell.cell_id)
                ):
                    output.quiet_wait_hint = True
                    cell.quiet_wait = None
                reminder = cell.computer.hold_reminder(cell.cell_id)
                if reminder and any(
                    part["type"] == "text" and reminder in part["value"]
                    for part in project_output_record(record)[1]
                ):
                    cell.shown_reminder = reminder
            except Exception:
                # Malformed user output cannot confer a selection or interrupt
                # the shared reader. Its normal delivery owner still settles it.
                output.computer_output = None
                logging.getLogger(__name__).exception(
                    "Could not match desktop output in Cell %s", cell.cell_id
                )
        return output

    def _record_error(self, cell: _Cell, error: Mapping[str, object] | None) -> None:
        if error is None:
            return
        incoming = dict(error)
        generic_exit = "Code Mode sidecar exited; VM state cannot be resumed"
        if (
            cell.error is not None
            and cell.error.get("message") == generic_exit
            and incoming.get("name") == "SidecarError"
            and incoming.get("message") != generic_exit
            and (
                cell.diagnostic_output is None
                or (
                    any(item is cell.diagnostic_output for item in cell.output)
                    and (
                        cell.output_lease is None
                        or cell.output[0] is not cell.diagnostic_output
                    )
                )
            )
        ):
            incoming["secondary_causes"] = {"SidecarExit": dict(cell.error)}
            cell.error = None
        if cell.error is None:
            cell.error = incoming
        elif dict(cell.error) != incoming:
            # A terminal fact has one primary cause. Transport/cleanup fallout
            # supplements that cause instead of replacing it with a generic exit.
            combined = dict(cell.error)
            causes = dict(combined.get("secondary_causes", {}))
            key = str(incoming.get("code") or incoming.get("name") or "Error")
            primary_key = str(combined.get("code") or combined.get("name") or "Error")
            if key != primary_key or incoming.get("message") != combined.get("message"):
                causes.setdefault(key, incoming)
            if causes:
                combined["secondary_causes"] = causes
            cell.error = combined
        if (
            cell.state not in _TERMINAL
            or cell.explicitly_stopped
            or self._closed
            or cell.output_delivery_rejected
        ):
            return
        record = {"kind": "error", "error": dict(cell.error)}
        previous = cell.diagnostic_output
        if previous is not None and any(item is previous for item in cell.output):
            if cell.output_lease is None or cell.output[0] is not previous:
                previous.value = record
                return
            # An in-flight canonical candidate is immutable. Necessary new
            # causal information may only be appended after the original record.
            if dict(cell.output_lease.record) == record:
                return
        elif previous is not None and previous.value == record:
            return
        output = _Output(record)
        cell.diagnostic_output = output
        self._append_output(cell, output)

    async def _ensure_started(self) -> None:
        async with self._startup:
            if self._closed:
                raise CodeModeError("unavailable", "Code Mode Host is closed")
            if self._sidecar_failure is not None:
                raise CodeModeError("unavailable", self._sidecar_failure)
            if self._process is not None:
                if self._process.returncode is not None:
                    raise CodeModeError(
                        "unavailable",
                        "Code Mode sidecar has exited; old cells cannot resume",
                    )
                return
            if not self._node.is_file():
                raise CodeModeError(
                    "runtime_unavailable",
                    "Prepared Code Mode Node runtime is missing; run tools/prepare_code_mode.py before build/install",
                )
            self._configured = asyncio.get_running_loop().create_future()
            self._process = await asyncio.create_subprocess_exec(
                str(self._node),
                str(self._script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=self.limits.cell_bytes + self.limits.control_bytes,
            )
            if self._closed:
                # Close may win while asyncio is creating the child, before
                # its handle is published. The startup owner still joins that
                # exact child; a closed Host never leaves a late sidecar live.
                if self._process.returncode is None:
                    self._process.terminate()
                await self._process.wait()
                raise CodeModeError(
                    "unavailable", "Code Mode Host closed during startup"
                )
            self._reader = asyncio.create_task(
                self._read_messages(), name="code-mode-sidecar"
            )
            self._stderr_reader = asyncio.create_task(
                self._drain_stderr(), name="code-mode-stderr"
            )
            await self._send({"type": "configure", "limits": asdict(self.limits)})
            await self._configured

    async def _send(self, message: Mapping[str, object]) -> None:
        payload = _json(dict(message)).encode("utf-8") + b"\n"
        if len(payload) > self.limits.cell_bytes + self.limits.control_bytes:
            raise CodeModeError(
                "ipc_boundary", "Code Mode IPC frame exceeds its physical boundary"
            )
        async with self._write_lock:
            process = self._process
            if (
                process is None
                or process.returncode is not None
                or process.stdin is None
            ):
                raise CodeModeError("unavailable", "Code Mode sidecar is unavailable")
            try:
                process.stdin.write(payload)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as error:
                raise CodeModeError(
                    "unavailable", "Code Mode sidecar disconnected"
                ) from error

    async def _drain_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        # Bounded diagnostic tail; guest console only uses the formal output path.
        tail = bytearray()
        while chunk := await self._process.stderr.read(
            min(4096, self.limits.control_bytes)
        ):
            tail.extend(chunk)
            if len(tail) > min(4096, self.limits.control_bytes):
                del tail[: -min(4096, self.limits.control_bytes)]
        if tail:
            diagnostic = tail.decode("utf-8", errors="replace")
            for cell in tuple(self._cells.values()):
                if (
                    cell.state not in _TERMINAL
                    or (cell.error or {}).get("name") == "SidecarError"
                ):
                    self._record_error(
                        cell, {"name": "SidecarError", "message": diagnostic}
                    )

    async def _read_messages(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        failure = "Code Mode sidecar exited; VM state cannot be resumed"
        try:
            while line := await self._process.stdout.readline():
                message = json.loads(line)
                if message["type"] == "configured":
                    assert self._configured is not None
                    self._configured.set_result(None)
                    continue
                cell = self._cells.get(message.get("cell_id", ""))
                if cell is None:
                    continue
                kind = message["type"]
                if kind == "admitted":
                    if self._computer is not None and "computer" in cell.tool_catalog:
                        cell.computer = self._computer
                        try:
                            cell.computer.cell_started(
                                cell.cell_id, cell.snapshot, cell.cancelled
                            )
                        except Exception as error:
                            cell.cancelled.set()
                            await self._safe_send(
                                {
                                    "type": "fail",
                                    "cell_id": cell.cell_id,
                                    "error": {
                                        "name": "ComputerError",
                                        "message": str(error),
                                    },
                                }
                            )
                    cell.admitted.set_result(None)
                elif kind == "rejected":
                    cell.admitted.set_exception(
                        CodeModeError(message["code"], message["message"])
                    )
                elif kind == "running":
                    if cell.state not in _TERMINAL:
                        cell.state = "running"
                elif kind == "output":
                    if cell.explicitly_stopped:
                        await self._safe_send(
                            {
                                "type": "release",
                                "cell_id": cell.cell_id,
                                "bytes": message["charge"],
                            }
                        )
                    else:
                        self._append_output(
                            cell,
                            self._guest_output(
                                cell, message["record"], message["charge"]
                            ),
                        )
                elif kind in ("call", "prepare", "name_hint"):
                    self._accept_request(cell, message)
                elif kind == "retained":
                    self._complete_retention(cell, message)
                elif kind == "discard_preparation":
                    cell.preparations.pop(
                        require_id(message["preparation"], "request"), None
                    )
                elif kind == "delivered":
                    pending = cell.pending.get(
                        require_id(message["request_id"], "request")
                    )
                    if pending is not None:
                        pending.delivered = True
                        pending.charge = 0  # Worker released the original parameters.
                        if (
                            pending.handshake is not None
                            and not pending.handshake.done()
                        ):
                            pending.handshake.set_result(None)
                elif kind == "terminal":
                    cell.state = (
                        "failed"
                        if cell.output_delivery_rejected and not cell.explicitly_stopped
                        else message["state"]
                    )
                    error = message.get("error")
                    if error and message["state"] == "failed" and cell.sent_method:
                        error = dict(error)
                        error["message"] = (
                            f"{error.get('message', '')}\n本 Cell 至少有一次 computer.{cell.sent_method} "
                            "已派发，脚本失败不会回滚。请先核实实际效果，勿直接重发。"
                        )
                    self._record_error(cell, error)
                    cell.terminal_event.set()
                    cell.cancelled.set()
                    cell.preparations.clear()
                    for pending in cell.pending.values():
                        if (
                            pending.handshake is not None
                            and not pending.handshake.done()
                        ):
                            pending.handshake.set_exception(
                                CodeModeError(
                                    "unavailable",
                                    "Cell stopped before Promise delivery",
                                )
                            )
                elif kind == "vm_released":
                    cell.vm_released.set()
                cell.changed.set()
                await self._collect(cell)
        except (ValueError, KeyError, asyncio.LimitOverrunError) as error:
            failure = f"Code Mode sidecar protocol failed: {error}"
        finally:
            self._sidecar_failure = failure
            if self._process.returncode is None and not self._closed:
                try:
                    self._process.terminate()
                except ProcessLookupError:
                    pass
            if self._configured is not None and not self._configured.done():
                self._configured.set_exception(
                    CodeModeError("runtime_unavailable", failure)
                )
            for cell in tuple(self._cells.values()):
                if not cell.admitted.done():
                    cell.admitted.set_exception(
                        CodeModeError("runtime_unavailable", failure)
                    )
                if cell.state not in _TERMINAL:
                    cell.state = "failed"
                    self._record_error(
                        cell, {"name": "SidecarError", "message": failure}
                    )
                for pending in cell.pending.values():
                    if pending.handshake is not None and not pending.handshake.done():
                        pending.handshake.set_exception(
                            CodeModeError("unavailable", failure)
                        )
                cell.vm_released.set()
                cell.terminal_event.set()
                cell.cancelled.set()
                for reservation in cell.reservations.values():
                    if not reservation.done():
                        reservation.set_result(False)
                cell.reservations.clear()
                cell.changed.set()
            for cell in tuple(self._cells.values()):
                await self._collect(cell)

    async def start(
        self,
        *,
        source: str,
        source_exec_attempt_id: str,
        turn_id: str,
        snapshot: object,
        tool_catalog: Mapping[str, object],
        invoke: CodeModeInvoke,
        decision_available: bool,
        prepare_batch: CodeModePrepareBatch | None = None,
        launch_output: Callable[[CodeModeOutputLease], None] | None = None,
    ) -> CodeModeCellSnapshot:
        if type(decision_available) is not bool:
            raise CodeModeError(
                "invalid_availability",
                "Code Mode Decision availability must be a boolean",
            )
        if "decide" not in tool_catalog:
            raise CodeModeError(
                "invalid_catalog", "Code Mode tool directory must include decide"
            )
        if type(source) is not str:
            raise CodeModeError("source_boundary", "Code Mode source must be a string")
        if prepare_batch is None:
            from pulsara_agent.conversation_kernel.subagents.collaboration_contracts import (
                prepare_batch_refs,
            )

            prepare_batch = prepare_batch_refs
        # Freeze the complete exact schemas; dispatch still checks live capability facts.
        catalog_json = json.dumps(
            dict(tool_catalog),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        catalog = json.loads(catalog_json)
        run_agent_fields = None
        if "run_agent" in catalog:
            try:
                fields = catalog["run_agent"]["parameters"]["properties"]["members"][
                    "items"
                ]["properties"]["parameters"]["properties"]
                if not isinstance(fields, dict) or "instruction" not in fields:
                    raise ValueError("missing assignment fields")
                run_agent_fields = list(fields)
            except (KeyError, TypeError, ValueError) as error:
                raise CodeModeError(
                    "invalid_catalog",
                    "run_agent requires its canonical member parameter schema",
                ) from error
        cell_id = random_id("cell")
        await self._ensure_started()
        cell = _Cell(
            cell_id,
            turn_id,
            source_exec_attempt_id,
            snapshot,
            catalog,
            invoke,
            prepare_batch,
            asyncio.get_running_loop().create_future(),
            launch_output=launch_output,
        )
        command = {
            "type": "start",
            "cell_id": cell_id,
            "source": source,
            "decision_available": decision_available,
            "run_agent_fields": run_agent_fields,
            "tool_names": [name for name in catalog if name != "computer"],
            "computer_methods": list(COMPUTER_METHODS)
            if "computer" in catalog
            else None,
            "catalog_bytes": len(catalog_json.encode("utf-8")) + 256,
        }
        if _bytes(command) > self.limits.cell_bytes + self.limits.control_bytes:
            raise CodeModeError(
                "ipc_boundary",
                "Code Mode source frame exceeds the current data boundary",
            )
        self._cells[cell_id] = cell
        try:
            await self._send(command)
            await asyncio.shield(cell.admitted)
        except BaseException:
            if cell.admitted.done() and cell.admitted.exception() is not None:
                self._cells.pop(cell_id, None)
            else:
                await self.stop(cell_id)
            raise
        # A silent, very short program can already be retired by the reader.
        # Capture its state here, before dropping the launching owner's reference.
        return self._snapshot(cell)

    async def wait_for_launch(
        self, admitted: CodeModeCellSnapshot, yield_time_ms: int
    ) -> CodeModeCellSnapshot:
        """Freeze the status and prepared output prefix at the same cut."""
        cell = self._cells.get(admitted.cell_id)
        if cell is None:
            return admitted
        try:
            if not yield_time_ms:
                return admitted
            try:
                async with asyncio.timeout(yield_time_ms / 1000):
                    while (
                        cell.state not in _TERMINAL
                        or cell.output
                        or cell.computer_finish is not None
                    ):
                        cell.changed.clear()
                        await cell.changed.wait()
            except TimeoutError:
                pass
            return self._snapshot(cell)
        finally:
            # No await before detaching. A head still being prepared belongs
            # to the queue, even if its JS log preceded the timeout.
            cell.launch_output = None
            charge, cell.launch_charge = cell.launch_charge, 0
            if charge and not cell.collecting:
                await self._safe_send(
                    {"type": "release", "cell_id": cell.cell_id, "bytes": charge}
                )

    def _accept_request(self, cell: _Cell, message: dict[str, object]) -> None:
        # No await between the live-cell decision and recording accepted submission.
        # stop() changes state in this same event-loop owner before sending control.
        if cell.cancelled.is_set():
            asyncio.create_task(
                self._safe_send(
                    {
                        "type": "release",
                        "cell_id": cell.cell_id,
                        "bytes": int(message["charge"]),
                    }
                )
            )
            return
        request_id = require_id(message["request_id"], "request")
        pending = _Pending(
            request_id,
            int(message["sequence"]) if message["type"] == "call" else None,
            str(message["tool_name"]) if message["type"] == "call" else None,
            int(message["charge"]),
        )
        cell.pending[request_id] = pending
        pending.task = asyncio.create_task(
            self._execute_request(cell, pending, message),
            name=f"code-mode:{cell.cell_id}:{request_id}",
        )

    async def _execute_request(
        self, cell: _Cell, pending: _Pending, message: Mapping[str, object]
    ) -> None:
        result: CodeModeToolResult | None = None
        try:
            arguments = json.loads(str(message["arguments_json"]))
            expected = list if message["type"] == "prepare" else dict
            if type(arguments) is not expected:
                raise CodeModeError(
                    "invalid_arguments",
                    "Preparation requires an array; tool arguments require an object",
                )
            _json(arguments)
            if cell.cancelled.is_set() or cell.state in _TERMINAL:
                raise CodeModeError(
                    "not_dispatched", "Cell stopped before tool submission"
                )
            if message["type"] == "name_hint":
                # Pure diagnostics over this Cell's own directory: no tool
                # executor, preparation, Agent identity or canonical write.
                if (
                    set(arguments) != {"kind", "name"}
                    or type(arguments["name"]) is not str
                    or arguments["kind"] not in ("tool", "assignment", "computer")
                ):
                    raise CodeModeError(
                        "invalid_arguments", "Invalid name hint request"
                    )
                if arguments["kind"] == "tool":
                    candidates = cell.tool_catalog.keys() - {"computer"}
                elif (
                    arguments["kind"] == "computer" and "computer" in cell.tool_catalog
                ):
                    candidates = COMPUTER_METHODS
                elif (
                    arguments["kind"] == "assignment"
                    and "run_agent" in cell.tool_catalog
                ):
                    candidates = cell.tool_catalog["run_agent"]["parameters"][
                        "properties"
                    ]["members"]["items"]["properties"]["parameters"]["properties"]
                else:
                    raise CodeModeError(
                        "invalid_arguments", "Unavailable name directory"
                    )
                result = CodeModeToolResult(
                    value=suggest_name(arguments["name"], candidates)
                )
            elif message["type"] == "prepare":
                if "run_agent" not in cell.tool_catalog:
                    raise CodeModeError(
                        "tool_unavailable",
                        "run_agent is not in this cell's frozen catalog",
                    )
                refs = cell.prepare_batch(arguments)
                # Keep only temporary identities, not an admitted batch or Work state.
                cell.preparations[pending.request_id] = (arguments, refs)
                result = CodeModeToolResult(
                    value={"request_id": pending.request_id, "refs": refs}
                )
            else:
                name = pending.tool_name
                assert name is not None
                if name not in cell.tool_catalog:
                    raise CodeModeError(
                        "tool_unavailable", "Tool is not in this cell's frozen catalog"
                    )
                if (
                    name == "computer"
                    and cell.computer
                    and message.get("rejected_selection")
                ):
                    cell.computer.select_failed(cell.cell_id)
                if name == "run_agent":
                    from pulsara_agent.conversation_kernel.subagents.collaboration_contracts import (
                        validate_batch_identities,
                    )

                    prepared = cell.preparations.pop(
                        require_id(message.get("preparation"), "request"), None
                    )
                    if prepared is None:
                        raise CodeModeError(
                            "invalid_batch", "Batch does not own prepared identities"
                        )
                    identities, refs = prepared
                    validate_batch_identities(arguments, refs)
                    if any(
                        ("target" in identity) != ("target" in member["parameters"])
                        for identity, member in zip(
                            identities, arguments["members"], strict=True
                        )
                    ):
                        raise CodeModeError(
                            "invalid_batch",
                            "Batch target changed after identities were prepared",
                        )
                invocation = CodeModeInvocation(
                    cell.cell_id,
                    pending.sequence,
                    name,
                    arguments,
                    cell.snapshot,
                    cell.source_exec_attempt_id,
                    cell.agent_message_cursors,
                    cell.cancelled,
                )
                pending.invocation = invocation
                try:
                    result = await cell.invoke(invocation)
                    cell.note_result(invocation, result)
                finally:
                    pending.invocation = None
            async with cell.delivery_lock:
                if cell.state not in _TERMINAL:
                    try:
                        await self._deliver(cell, pending, result)
                    except CodeModeError as error:
                        if cell.state not in _TERMINAL:
                            if pending.sequence is None:
                                cell.preparations.pop(pending.request_id, None)
                            # Preserve accepted business effects, reject only the transport.
                            transport = CodeModeToolResult(
                                state=result.state,
                                error_code=error.code,
                                error_message=str(error),
                                result_id=result.result_id,
                                result_entry_id=result.result_entry_id,
                                has_result=False,
                            )
                            await self._deliver(cell, pending, transport)
                if not pending.delivered and pending.sequence is not None:
                    await self._late_result(cell, pending, result)
        except Exception as error:
            if pending.sequence is None:
                cell.preparations.pop(pending.request_id, None)
            code = error.code if isinstance(error, CodeModeError) else "bridge_error"
            failure = CodeModeToolResult(
                state="FAILED",
                error_code=code,
                error_message=str(error),
                has_result=False,
            )
            async with cell.delivery_lock:
                if cell.state not in _TERMINAL:
                    try:
                        await self._deliver(cell, pending, failure)
                    except (CodeModeError, OSError):
                        pass
                if not pending.delivered and pending.sequence is not None:
                    await self._late_result(cell, pending, result or failure)
        finally:
            if pending.charge:
                await self._safe_send(
                    {
                        "type": "release",
                        "cell_id": cell.cell_id,
                        "bytes": pending.charge,
                    }
                )
            cell.pending.pop(pending.request_id, None)
            cell.changed.set()
            await self._collect(cell)

    async def _deliver(
        self, cell: _Cell, pending: _Pending, result: CodeModeToolResult
    ) -> None:
        if result.error_code is None:
            value = result.value
        else:
            value = {
                "code": result.error_code,
                "message": result.error_message or "Tool failed",
                **({"result": result.value} if result.has_result else {}),
            }
        encoded = _json(value)
        pending.handshake = asyncio.get_running_loop().create_future()
        await self._send(
            {
                "type": "result",
                "cell_id": cell.cell_id,
                "request_id": pending.request_id,
                "json": encoded,
                "error": result.error_code is not None,
            }
        )
        await pending.handshake
        try:
            if result.delivery_succeeded is not None:
                await result.delivery_succeeded()
        except Exception as error:
            diagnostic = {
                "name": "DeliveryOwnerError",
                "code": "delivery_owner_error",
                "message": str(error)[:512],
                "result_id": result.result_id,
                "result_entry_id": result.result_entry_id,
            }
            await self._safe_send(
                {"type": "fail", "cell_id": cell.cell_id, "error": diagnostic}
            )
            await cell.terminal_event.wait()
            raise CodeModeError(
                "delivery_owner_error",
                "Tool value arrived, but its delivery owner failed",
            ) from error
        else:
            await self._safe_send(
                {
                    "type": "resume",
                    "cell_id": cell.cell_id,
                    "request_id": pending.request_id,
                    "keep_preparation": pending.request_id in cell.preparations
                    and result.error_code is None,
                }
            )

    @staticmethod
    def _complete_retention(cell: _Cell, message: Mapping[str, object]) -> None:
        key = require_id(message["reservation"], "request")
        reservation = cell.reservations.pop(key, None)
        if reservation is not None and not reservation.done():
            reservation.set_result(message["accepted"])

    async def retain_data(self, cell_id: str, size: int) -> bool:
        """Share existing VM working-data admission with native desktop transfers."""
        cell = self._cells.get(cell_id)
        if cell is None:
            return False
        reservation = asyncio.create_task(self._retain_data(cell, size))
        try:
            return await asyncio.shield(reservation)
        except asyncio.CancelledError:
            if await reservation:
                await self.release_data(cell_id, size)
            raise

    async def release_data(self, cell_id: str, size: int) -> None:
        if size > 0 and cell_id in self._cells:
            await self._safe_send(
                {"type": "release", "cell_id": cell_id, "bytes": size}
            )

    async def _retain_data(self, cell: _Cell, size: int) -> bool:
        if size <= 0:
            return True
        if (
            self._process is None
            or self._process.returncode is not None
            or self._sidecar_failure is not None
        ):
            return False
        key = random_id("request")
        while key in cell.reservations:
            key = random_id("request")
        future = asyncio.get_running_loop().create_future()
        cell.reservations[key] = future
        try:
            await self._send(
                {
                    "type": "retain",
                    "cell_id": cell.cell_id,
                    "reservation": key,
                    "bytes": size,
                }
            )
            return await future
        except (CodeModeError, OSError):
            return False
        finally:
            cell.reservations.pop(key, None)

    async def _late_result(
        self, cell: _Cell, pending: _Pending, result: CodeModeToolResult
    ) -> None:
        # Explicit cancellation keeps canonical effects readable without
        # scheduling a new model turn for a stopped script.
        if cell.explicitly_stopped or self._closed:
            return
        # Preserve canonical identity and lazily read its accepted projection.
        retained = replace(result, delivery_succeeded=None)
        if result.read_undelivered is not None:
            retained = replace(retained, value=None)
        pointer = {
            "sequence": pending.sequence,
            "tool_name": pending.tool_name,
            "result_id": result.result_id,
            "result_entry_id": result.result_entry_id,
        }
        size = _bytes(pointer) + 256
        if result.read_undelivered is None:
            try:
                size += _bytes(result.value)
            except CodeModeError:
                retained = replace(retained, value=None)
        charge = pending.charge
        if size > charge and not await self._retain_data(cell, size - charge):
            # Pending-call admission already reserved its small canonical locator.
            # Never retain the raw value when additional data cannot be admitted.
            retained = replace(retained, value=None)
            self._record_error(
                cell,
                {
                    "name": "ResourceError",
                    "code": "data_boundary",
                    "message": "Accepted late result exceeds the cell data boundary",
                    "result_id": result.result_id,
                    "result_entry_id": result.result_entry_id,
                },
            )
        else:
            charge = max(charge, size)
        # Stop may have fenced this Cell while retain waited for the sidecar.
        # Its existing pending owner releases the complete retained charge.
        pending.charge = charge
        if cell.explicitly_stopped or self._closed:
            return
        pending.charge = 0
        self._append_output(
            cell,
            _Output(
                None,
                charge=charge,
                result=retained,
                sequence=pending.sequence,
                tool_name=pending.tool_name,
            ),
        )

    async def _safe_send(self, message: Mapping[str, object]) -> None:
        try:
            await self._send(message)
        except (CodeModeError, OSError):
            pass

    def _cell(self, cell_id: str) -> _Cell:
        try:
            require_id(cell_id, "cell")
        except ValueError as error:
            raise CodeModeError("invalid_arguments", str(error)) from error
        cell = self._cells.get(cell_id)
        if cell is None:
            raise CodeModeError(
                "unavailable", "当前 Host 没有这个 Cell 的执行实例。可用 query_cells 查看本会话中保存的状态。"
            )
        return cell

    def capture_cell(self, cell_id: str) -> CodeModeCellSnapshot:
        """Capture source provenance and metadata without an output reservation."""
        self._require_query_available()
        return self._snapshot(self._cell(cell_id))

    def find_cell_snapshot(self, cell_id: str) -> CodeModeCellSnapshot | None:
        """Observe live facts for a detail query even if execution is unavailable."""
        cell = self._cells.get(cell_id)
        return self._snapshot(cell) if cell is not None else None

    @staticmethod
    def _snapshot(cell: _Cell) -> CodeModeCellSnapshot:
        return CodeModeCellSnapshot(
            cell.cell_id,
            cell.state,
            bool(cell.output),
            cell.pending_calls,
            MappingProxyType(dict(cell.error)) if cell.error is not None else None,
            cell.source_exec_attempt_id,
        )

    _PARTICIPATION_BITS = {"query": 1, "wait": 2, "message": 4, "stop": 8}

    def mark_cell_participation_incomplete(self, cell_id: str) -> None:
        cell = self._cells.get(cell_id)
        if cell is not None:
            cell.participation_incomplete = True
            cell.changed.set()

    def observe_agent_participation(
        self, cell_id: str, references: tuple[CellParticipationReference, ...]
    ) -> None:
        """Offer verified identities without waiting for advisory budget admission."""
        cell = self._cells.get(cell_id)
        if cell is None or self._closed or self._sidecar_failure is not None:
            return
        incoming: dict[tuple[str, str | None], int] = {}
        for agent_id, work_id, kind in references:
            bit = self._PARTICIPATION_BITS[kind]
            key = (agent_id, work_id)
            incoming[key] = incoming.get(key, 0) | bit
        new = {}
        for key, bits in incoming.items():
            if key in cell.participants:
                cell.participants[key] |= bits
            elif (
                cell.participation_pending is not None
                and key in cell.participation_pending
            ):
                cell.participation_pending[key] |= bits
            else:
                new[key] = bits
        if not new:
            cell.changed.set()
            return
        if cell.participation_pending is not None:
            cell.participation_incomplete = True
            cell.changed.set()
            return
        charge = sum(
            len(
                _json(
                    {"agent_id": agent, "work_id": work, "kinds": f"{bits:08x}"}
                ).encode("utf-8")
            )
            for (agent, work), bits in new.items()
        )
        cell.participation_pending = new
        cell.changed.set()

        async def reserve():
            try:
                accepted = await self._retain_data(cell, charge)
                if self._cells.get(cell_id) is not cell:
                    return  # forget releases any accepted reservation
                if accepted:
                    cell.participants.update(cell.participation_pending or {})
                else:
                    cell.participation_incomplete = True
            except asyncio.CancelledError:
                if self._cells.get(cell_id) is cell:
                    cell.participation_incomplete = True
                raise
            except Exception:
                if self._cells.get(cell_id) is cell:
                    cell.participation_incomplete = True
            finally:
                if self._cells.get(cell_id) is cell:
                    cell.participation_pending = None
                    cell.participation_task = None
                    cell.changed.set()

        cell.participation_task = asyncio.create_task(
            reserve(), name=f"cell-participation:{cell_id}"
        )

    def query_cell_participants(
        self, cell_id: str, *, cursor: str | None = None, max_items: int = 50
    ) -> dict[str, object]:
        self._require_query_available()
        cell = self._cell(cell_id)
        if max_items is not None and (type(max_items) is not int or max_items < 1):
            raise CodeModeError(
                "invalid_arguments", "max_items must be a positive integer"
            )
        if cursor is not None and not isinstance(cursor, str):
            raise CodeModeError(
                "invalid_arguments", "participant cursor must be a string"
            )
        rows = sorted(
            (agent + "|" + (work or ""), agent, work, bits)
            for (agent, work), bits in cell.participants.items()
        )
        rows = [row for row in rows if cursor is None or row[0] > cursor]
        selected = rows[:max_items]
        coverage = (
            "incomplete"
            if cell.participation_incomplete or cell.participation_pending is not None
            else "complete"
        )
        return {
            "participation_coverage": coverage,
            "items": [
                {
                    "agent_id": agent,
                    "work_id": work,
                    "kinds": [
                        kind
                        for kind, bit in self._PARTICIPATION_BITS.items()
                        if bits & bit
                    ],
                }
                for _, agent, work, bits in selected
            ],
            "next_cursor": selected[-1][0] if len(rows) > len(selected) else None,
        }

    def _require_query_available(self) -> None:
        if (
            self._closed
            or self._sidecar_failure is not None
            or (self._process is not None and self._process.returncode is not None)
        ):
            raise CodeModeError("unavailable", "Code Mode Host is unavailable")

    def list_cell_snapshots(
        self, *, cursor: str | None = None, max_items: int | None = 50
    ) -> dict[str, object]:
        """Read the current Host inventory without an output reservation."""
        self._require_query_available()
        if cursor is not None:
            try:
                require_id(cursor, "cell")
            except ValueError as error:
                raise CodeModeError(
                    "invalid_arguments", "cursor must be a canonical Cell ID"
                ) from error
        if max_items is not None and (type(max_items) is not int or max_items < 1):
            raise CodeModeError(
                "invalid_arguments", "max_items must be a positive integer"
            )
        cells = sorted(
            (
                cell
                for cell in self._cells.values()
                if cursor is None or cell.cell_id > cursor
            ),
            key=lambda cell: cell.cell_id,
        )
        selected = cells[:max_items]
        return {
            "cells": [
                {
                    "target": cell_target(cell.cell_id),
                    "state": cell.state,
                    "has_unread_output": bool(cell.output),
                    "pending_calls": cell.pending_calls,
                }
                for cell in selected
            ],
            "has_more": len(cells) > len(selected),
            "next_cursor": selected[-1].cell_id if len(cells) > len(selected) else None,
        }

    def pending_output_cells(self) -> tuple[str, ...]:
        return tuple(cell.cell_id for cell in self._cells.values() if cell.output)

    async def lease_output(self, cell_id: str) -> CodeModeOutputLease | None:
        cell = self._cell(cell_id)
        async with cell.output_lock:
            cell.output_borrowing = True
            try:
                lease = await self._lease_output(cell_id)
                if (
                    lease is None or cell.launch_output is None
                    or not self.output_delivery_allowed(lease)
                ):
                    return lease
                # Transfer the prepared head exactly once, before a queue
                # candidate can exist. Keep its reservation through the wait.
                cell.launch_output(lease)
                cell.launch_charge += cell.output.popleft().charge
                cell.output_lease = None
                cell.changed.set()
                if cell.output:
                    self._wake_output()
                return None
            finally:
                cell.output_borrowing = False
                if cell.explicitly_stopped and cell.output_lease is None:
                    await self._stop_cell(cell)
                else:
                    await self._collect(cell)

    async def _lease_output(self, cell_id: str) -> CodeModeOutputLease | None:
        """Borrow only the head record; UNKNOWN keeps this exact object owned."""
        cell = self._cell(cell_id)
        if cell.output_lease is not None:
            return cell.output_lease
        if not cell.output or cell.explicitly_stopped or self._closed:
            return None
        item = cell.output[0]
        record = item.value
        if record is None:
            result = item.result
            assert result is not None
            body = (
                await result.read_undelivered()
                if result.read_undelivered
                else result.value
            )
            record = (
                {"kind": "tool_result", "tool_name": item.tool_name, "value": body}
                if result.has_result
                else {
                    "kind": "error",
                    "error": {
                        "name": "ToolError",
                        "message": result.error_message or "Tool result unavailable",
                    },
                }
            )
        # Freeze the full typed value rather than aliasing a mutable diagnostic.
        frozen = deepcopy(dict(record))
        lease = CodeModeOutputLease(
            cell.cell_id,
            cell.turn_id,
            cell.source_exec_attempt_id,
            item.record_sequence,
            MappingProxyType(frozen),
            cell.snapshot,
            datetime.now(timezone.utc),
            computer_output=item.computer_output,
        )
        if self._output_preparer is not None:
            # The same reservation follows the record through preparation,
            # delivery and release. Optional guidance must never displace output.
            async def reserve(size: int, *, optional: bool = False) -> bool:
                additional = max(0, size + 256 - item.charge)
                if not additional or await self._retain_data(cell, additional):
                    item.charge += additional
                    return True
                if not optional:
                    cell.output_lease = lease
                    error = CodeModeError(
                        "data_boundary",
                        "Prepared Cell output exceeds the current data boundary",
                    )
                    logging.getLogger(__name__).warning(
                        "Cell output rejected cell=%s record_sequence=%s reason=%s",
                        cell.cell_id,
                        lease.record_sequence,
                        error,
                    )
                    await self.reject_output_delivery(lease, error)
                return False

            if self._output_quoter is not None:
                quoted = await self._output_quoter(lease)
                if not await reserve(quoted):
                    return None
            content = await self._output_preparer(lease)
            lease = replace(lease, record=content.record, content=content)
            cell.output_lease = lease
            if not await reserve(content.resource_quote.canonical_expanded_bytes):
                return None
            if item.quiet_wait_hint:
                advised = replace(
                    content,
                    record={
                        "kind": content.storage_kind,
                        "content": [
                            *content.storage_parts,
                            {"type": "text", "value": _QUIET_WAIT_HINT},
                        ],
                    },
                )
                if await reserve(
                    advised.resource_quote.canonical_expanded_bytes, optional=True
                ):
                    lease = replace(lease, record=advised.record, content=advised)
            item.value = lease.record
        cell.output_lease = lease
        return lease

    def output_delivery_allowed(self, lease: CodeModeOutputLease) -> bool:
        cell = self._cell(lease.cell_id)
        return not self._closed and not cell.explicitly_stopped

    async def acknowledge_output(
        self, lease: CodeModeOutputLease, *, accepted: bool = True
    ) -> None:
        cell = self._cell(lease.cell_id)
        if cell.output_lease is not lease:
            raise CodeModeError(
                "invalid_observation", "Output is not the current admission owner"
            )
        if not accepted and self.output_delivery_allowed(lease):
            raise CodeModeError(
                "invalid_observation",
                "A live output must remain pending until accepted",
            )
        if accepted and lease.computer_output is not None and lease.content is not None:
            try:
                lease.computer_output.bind(lease.content)
            except Exception:
                # Queue acceptance already settled. A failed local association
                # cannot invalidate it or ask for another delivery.
                logging.getLogger(__name__).exception(
                    "Could not match accepted desktop output in Cell %s", cell.cell_id
                )
        item = cell.output.popleft()
        assert item.record_sequence == lease.record_sequence
        cell.output_lease = None
        cell.changed.set()
        if item.charge:
            await self._safe_send(
                {"type": "release", "cell_id": cell.cell_id, "bytes": item.charge}
            )
        await self._collect(cell)
        if cell.output:
            self._wake_output()

    async def reject_output_delivery(
        self, lease: CodeModeOutputLease, error: CodeModeError
    ) -> dict[str, object]:
        """Settle a definitively rejected queue input, never an unknown write.

        The caller has proved this candidate was not accepted. Return its actual
        failure for the existing logger without another queue input or tombstone.
        """
        cell = self._cell(lease.cell_id)
        if cell.output_lease is not lease:
            raise CodeModeError(
                "invalid_observation", "Output is not the current admission owner"
            )
        if not isinstance(error, CodeModeError):
            raise TypeError("Rejected Cell output requires a typed CodeModeError")
        item = cell.output.popleft()
        assert item.record_sequence == lease.record_sequence
        cell.output_lease = None
        cell.output_delivery_rejected = True
        cell.cancelled.set()
        cell.state = "failed"
        self._record_error(
            cell,
            {"name": "OutputDeliveryError", "code": error.code, "message": str(error)},
        )
        if item.charge:
            await self._safe_send(
                {"type": "release", "cell_id": cell.cell_id, "bytes": item.charge}
            )
        await self._safe_send(
            {"type": "fail", "cell_id": cell.cell_id, "error": dict(cell.error or {})}
        )
        cell.changed.set()
        failure = {
            "cell_id": cell.cell_id,
            "source_turn_id": cell.turn_id,
            "source_exec_attempt_id": cell.source_exec_attempt_id,
            "record_sequence": lease.record_sequence,
            "delivery": "rejected",
            "error": deepcopy(dict(cell.error or {})),
        }
        await self._collect(cell)
        if cell.output:
            self._wake_output()
        return failure

    async def wait_state(
        self, cell_id: str, yield_time_ms: int = MANAGE_CELL_DEFAULT_YIELD_MS
    ) -> dict[str, object]:
        if type(yield_time_ms) is not int or not 0 <= yield_time_ms <= CELL_MAX_YIELD_MS:
            raise CodeModeError(
                "invalid_arguments", "yield_time_ms must be between 0 and 30000"
            )
        cell = self._cell(cell_id)
        if cell.state not in _TERMINAL and yield_time_ms:
            try:
                await asyncio.wait_for(cell.terminal_event.wait(), yield_time_ms / 1000)
            except TimeoutError:
                pass
        value: dict[str, object] = {
            "target": cell_target(cell.cell_id),
            "state": cell.state,
            "pending_calls": cell.pending_calls,
        }
        if cell.error is not None:
            value["error"] = dict(cell.error)
        return value

    async def _finish_computer(self, cell: _Cell, success: bool) -> None:
        assert cell.computer is not None
        try:
            reminder = await cell.computer.cell_finished(cell.cell_id, success=success)
            if (
                success
                and reminder
                and reminder != cell.shown_reminder
                and not cell.explicitly_stopped
                and cell.state == "completed"
            ):
                record = {
                    "kind": "log",
                    "values": [{"type": "text", "value": reminder}],
                }
                charge = _bytes(record) + 256
                if not await self._retain_data(cell, charge):
                    raise CodeModeError(
                        "resource_exhausted",
                        "Cannot deliver held-input warning. " + reminder,
                    )
                if cell.explicitly_stopped or cell.state != "completed":
                    await self.release_data(cell.cell_id, charge)
                else:
                    self._append_output(cell, _Output(record, charge))
        except Exception as error:
            cell.state = "failed"
            self._record_error(cell, {"name": "ComputerError", "message": str(error)})
        finally:
            try:
                await self._collect(cell)
            finally:
                if cell.computer_finish is asyncio.current_task():
                    cell.computer_finish = None
                    cell.changed.set()
                    # Stop can also win while the existing outcome saver awaits.
                    if success and cell.explicitly_stopped:
                        await self._collect(cell)

    async def _collect(self, cell: _Cell) -> None:
        # The reader must keep servicing cancellation, other Cells and retain
        # replies while native cleanup runs. Never wait here for unread output.
        if cell.computer is not None and cell.state in _TERMINAL:
            if (
                cell.computer_finish is not None
                and cell.computer_finish is not asyncio.current_task()
            ):
                return
            success = cell.state == "completed" and not cell.explicitly_stopped
            if cell.computer_success != success:
                if any(item.tool_name == "computer" for item in cell.pending.values()):
                    return
                # Stop or definite output rejection may follow VM completion.
                # In that case only this Cell's retained inputs are released.
                cell.computer_success = success
                cell.computer_finish = asyncio.create_task(
                    self._finish_computer(cell, success),
                    name=f"computer:{cell.cell_id}",
                )
                return
        if (
            self._cells.get(cell.cell_id) is cell
            and not cell.collecting
            and cell.state in _TERMINAL
            and not cell.pending
            and not cell.output
            and cell.output_lease is None
            and not cell.output_borrowing
            and cell.vm_released.is_set()
        ):
            cell.collecting = True
            if cell.participation_task is not None:
                cell.participation_task.cancel()
            try:
                if self._save_outcome is not None and cell.admitted.done() and not cell.admitted.exception():
                    diagnostic = str(cell.error.get("message", cell.error)) if cell.error else None
                    await self._save_outcome(cell.source_exec_attempt_id, cell.state, diagnostic)
            except Exception:
                logging.getLogger(__name__).exception("Could not save the outcome of Cell %s", cell.cell_id)
            finally:
                self._cells.pop(cell.cell_id, None)
            await self._safe_send({"type": "forget", "cell_id": cell.cell_id})

    @staticmethod
    def _mark_cell_stopped(cell: _Cell) -> None:
        # No await: every member of a turn/Host scope is fenced before any VM
        # join, database observation or resource release can suspend Stop.
        cell.explicitly_stopped = True
        cell.cancelled.set()
        retained = (
            cell.output[0]
            if cell.output and (cell.output_lease is not None or cell.output_borrowing)
            else None
        )
        cell.discarded_output_charge += sum(
            item.charge for item in cell.output if item is not retained
        )
        cell.output = deque(() if retained is None else (retained,))
        cell.changed.set()

    def mark_turn_stopped(self, turn_id: str) -> None:
        for cell in tuple(self._cells.values()):
            if cell.turn_id == turn_id:
                self._mark_cell_stopped(cell)

    def mark_all_stopped(self) -> None:
        for cell in tuple(self._cells.values()):
            self._mark_cell_stopped(cell)

    async def _stop_cell(self, cell: _Cell) -> dict[str, object]:
        self._mark_cell_stopped(cell)
        released, cell.discarded_output_charge = cell.discarded_output_charge, 0
        if released:
            await self._safe_send(
                {"type": "release", "cell_id": cell.cell_id, "bytes": released}
            )
        if cell.state not in _TERMINAL:
            cell.cancelled.set()
            await self._safe_send({"type": "stop", "cell_id": cell.cell_id})
            await cell.terminal_event.wait()
        value = {
            "target": cell_target(cell.cell_id),
            "state": cell.state,
            "pending_calls": cell.pending_calls,
        }
        if cell.error is not None:
            value['error'] = dict(cell.error)
        await self._collect(cell)
        while cell.computer_finish is not None:
            await asyncio.shield(cell.computer_finish)
        if cell.output_lease is not None:
            self._wake_output()
        return value

    async def stop(self, cell_id: str) -> dict[str, object]:
        if self._closed:
            raise CodeModeError("unavailable", "Code Mode Host is closed")
        return await self._stop_cell(self._cell(cell_id))

    async def stop_turn(self, turn_id: str) -> None:
        self.mark_turn_stopped(turn_id)
        for cell in tuple(self._cells.values()):
            if cell.turn_id == turn_id:
                await self._stop_cell(cell)

    def snapshot_cell_index(self) -> tuple[dict[str, object], ...]:
        if self._closed:
            return ()
        return tuple(
            {
                "cell_id": cell.cell_id,
                "state": cell.state,
                "has_unread_output": bool(cell.output),
                "pending_calls": cell.pending_calls,
            }
            for cell in self._cells.values()
        )

    def freeze_compaction_handoff(self) -> tuple[dict[str, object], ...]:
        """Observe pending work on the owner loop without consuming or retaining it."""
        self._require_query_available()
        return tuple(
            {
                "target": cell_target(cell.cell_id),
                "state": cell.state,
                "has_unread_output": bool(cell.output),
                "pending_calls": cell.pending_calls,
            }
            for cell in sorted(self._cells.values(), key=lambda item: item.cell_id)
            if (
                cell.state not in _TERMINAL
                or cell.output
                or cell.pending
                or cell.computer_finish
            )
        )

    def has_live_cells(self) -> bool:
        return any(
            cell.state not in _TERMINAL or cell.pending or cell.computer_finish
            for cell in self._cells.values()
        )

    @property
    def local_children_stopped(self) -> bool:
        return (
            self._closed
            and not self._startup.locked()
            and (self._process is None or self._process.returncode is not None)
        )

    @property
    def physical_close_complete(self) -> bool:
        return (
            self.local_children_stopped
            and self._computer is None
            and all(cell.computer_finish is None for cell in self._cells.values())
            and all(
                pending.task is None or pending.task.done()
                for cell in self._cells.values()
                for pending in cell.pending.values()
            )
            and all(
                task is None or task.done()
                for task in (self._reader, self._stderr_reader)
            )
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.mark_all_stopped()
        for cell in tuple(self._cells.values()):
            await self._stop_cell(cell)
        if self._process is not None:
            await self._safe_send({"type": "close"})
        # In-flight effects settle in their existing owner; VM termination never drops them.
        tasks = [
            pending.task
            for cell in self._cells.values()
            for pending in cell.pending.values()
            if pending.task is not None
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._computer is not None:
            for cell in tuple(self._cells.values()):
                while cell.computer_finish is not None:
                    await asyncio.shield(cell.computer_finish)
        if self._process is not None:
            if self._process.stdin is not None:
                self._process.stdin.close()
            await self._process.wait()
        if self._reader is not None:
            await self._reader
        if self._stderr_reader is not None:
            await self._stderr_reader
        # A late spawn is joined by the existing startup owner above. Waiting
        # for its original lock also covers the pre-publication handle gap.
        async with self._startup:
            pass
        # An ambiguous queue admission still owns its original record until
        # exact confirmation. Closing never manufactures another delivery.
        self._cells = {
            key: cell
            for key, cell in self._cells.items()
            if cell.output_lease is not None
        }
        if self._computer is not None:
            await self._computer.aclose()
            self._computer = None
