"""Private, connection-owned desktop RPC over the existing child JSON lines.

The kernel owns validated arguments, bindings and interpretation of the result.
The Electron parent owns policy, native actions and cancellation settlement.
Transfers share Code Mode's working-data reservations and never name a file.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
from typing import TYPE_CHECKING

from pulsara_agent.code_mode.contracts import CodeModeLimits
from pulsara_agent.code_mode.json_values import check_json
from pulsara_agent.identity import require_id, random_id

if TYPE_CHECKING:
    from pulsara_agent.code_mode.host import CodeModeHost

# Existing asyncio.StreamReader and Code Mode control boundary, LF included.
CONTROL_LINE_BYTES = CodeModeLimits().control_bytes
_STOPPED = "桌面控制连接已关闭。请核实当前操作与输入释放状态，勿自动重试。"
# Code Mode reserves separate control scratch. A full data budget must not
# prevent the owning ROOT from releasing input or yielding to its user.
_CONTROL = frozenset({"releaseAll", "up", "closeSession", "handoff", "forget"})


def encode_frame(frame: dict) -> bytes:
    return (
        json.dumps(
            frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        + b"\n"
    )


def _failure(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _exhausted(*, result: bool = False) -> dict:
    warning = "请先核实操作与释放状态，勿自动重试。" if result else ""
    return _failure(
        "resource_exhausted",
        warning + "桌面数据超出当前容量，请缩小图片、限制范围或按子树读取。",
    )


def _charge(size: int) -> int:
    # A UTF-8 body (including any embedded PNG Base64) overlaps its decoded
    # representation or one Base64 chunk. Only one chunk per call is in flight.
    return size + max(size, min(CONTROL_LINE_BYTES, 4 * ((size + 2) // 3)))


def _check(valid: object) -> None:
    if not valid:
        raise ValueError("invalid computer control frame")


@dataclass(slots=True)
class _Transfer:
    size: int
    buffer: bytearray | None
    offset: int = 0

    def append(self, frame: dict) -> None:
        _check(
            set(frame) == {"type", "requestId", "offset", "value"}
            and type(frame["offset"]) is int
            and frame["offset"] == self.offset
            and type(frame["value"]) is str
            and frame["value"]
        )
        part = base64.b64decode(frame["value"], validate=True)
        end = self.offset + len(part)
        _check(end <= self.size and base64.b64encode(part).decode() == frame["value"])
        if self.buffer is not None:
            self.buffer[self.offset : end] = part
        self.offset = end


@dataclass(slots=True)
class _Call:
    cell_id: str
    session_id: str
    method: str
    reply: asyncio.Future[dict | None]
    budget: CodeModeHost | None
    reservation: asyncio.Lock = field(default_factory=asyncio.Lock)
    charge: int = 0
    sent: bool = False
    submitted: bool = False
    cancelled: bool = False
    transfer: _Transfer | None = None


class DesktopComputerHost:
    """One instance for one Electron parent pipe, across all its live sessions."""

    def __init__(
        self,
        emit: Callable[[dict], None],
        *,
        drain: Callable[[], Awaitable[None]] | None = None,
        limits: CodeModeLimits = CodeModeLimits(),
    ):
        self._emit = emit
        self._drain = drain
        self._limits = limits
        self._pending: dict[str, _Call] = {}
        self._stops: set[Callable[[str | None, str], None]] = set()
        self._closed = False

    def human_turn_started(self, session_id: str) -> None:
        # A turn belongs to the Kernel, never to a Cell or a pending RPC.
        self._notify("computer-human-turn", session_id)

    def desktop_idle(self, session_id: str) -> None:
        self._notify("computer-idle", session_id)

    def _notify(self, kind: str, session_id: str) -> None:
        try:
            self._send(
                {
                    "type": kind,
                    "sessionId": require_id(session_id, "session"),
                }
            )
        except ConnectionError:
            # The desktop can go away independently of ordinary conversation.
            return

    def subscribe_stop(
        self, callback: Callable[[str | None, str], None]
    ) -> Callable[[], None]:
        if self._closed:
            raise ConnectionError(_STOPPED)
        self._stops.add(callback)
        return lambda: self._stops.discard(callback)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for call in self._pending.values():
            if not call.reply.done():
                call.reply.set_result(None)
        callbacks, self._stops = self._stops, set()
        for callback in callbacks:
            callback(None, "disconnected")

    async def _reserve(self, call: _Call, size: int) -> bool:
        # The desktop pipe spans sessions; CodeModeHost also counts the actual
        # Cell's source, other pending calls and not-yet-accepted output.
        host = cell = 0
        for other in self._pending.values():
            host += other.charge
            if other.cell_id == call.cell_id:
                cell += other.charge
        if (
            cell + size > self._limits.cell_bytes
            or host + size > self._limits.host_bytes
        ):
            return False
        async with call.reservation:
            call.charge += size
            reserved = False
            try:
                reserved = call.budget is None or await call.budget.retain_data(
                    call.cell_id, size
                )
                return reserved
            finally:
                if not reserved:
                    call.charge -= size

    def _send(self, frame: dict) -> None:
        if self._closed:
            raise ConnectionError(_STOPPED)
        try:
            self._emit(frame)
        except OSError as exc:
            self.close()
            raise ConnectionError(_STOPPED) from exc

    async def _flush(self) -> None:
        if self._drain is not None:
            try:
                await self._drain()
            except OSError as exc:
                self.close()
                raise ConnectionError(_STOPPED) from exc
        # StreamWriter.drain() may complete synchronously on a writable pipe.
        # Allow shutdown and cancellation to run between consecutive chunks.
        await asyncio.sleep(0)

    def _cancel(self, request_id: str, call: _Call) -> None:
        if call.cancelled or call.reply.done():
            return
        call.cancelled = True
        if call.sent:
            self._send({"type": "computer-cancel", "requestId": request_id})

    async def request(
        self,
        *,
        session_id: str,
        cell_id: str,
        call_id: str,
        method: str,
        data: dict,
        cancel: asyncio.Event | None = None,
        budget: CodeModeHost | None = None,
    ) -> dict:
        if self._closed:
            raise ConnectionError(_STOPPED)
        _check(
            type(method) is str
            and method.isascii()
            and method.isalpha()
            and type(data) is dict
        )
        request_id = random_id("request")
        while request_id in self._pending:
            request_id = random_id("request")
        header = {
            "type": "computer-request",
            "requestId": request_id,
            "sessionId": require_id(session_id, "session"),
            "cellId": require_id(cell_id, "cell"),
            "callId": require_id(call_id, "call"),
            "method": method,
        }
        call = _Call(
            cell_id,
            session_id,
            method,
            asyncio.get_running_loop().create_future(),
            budget,
        )
        self._pending[request_id] = call
        exchange = asyncio.create_task(self._exchange(call, header, data, cancel))
        watch = asyncio.create_task(cancel.wait()) if cancel is not None else None
        try:
            if watch is not None:
                await asyncio.wait(
                    (watch, exchange), return_when=asyncio.FIRST_COMPLETED
                )
                if watch.done():
                    self._cancel(request_id, call)
            return await asyncio.shield(exchange)
        except asyncio.CancelledError:
            # A Task cancellation cannot discard the native release owner.
            self._cancel(request_id, call)
            while not exchange.done():
                try:
                    await asyncio.shield(exchange)
                except asyncio.CancelledError:
                    continue
            exchange.result()
            raise
        finally:
            if watch is not None:
                watch.cancel()

    async def _exchange(
        self, call: _Call, header: dict, data: dict, cancel: asyncio.Event | None
    ) -> dict:
        request_id = header["requestId"]

        def cancelled() -> bool:
            if cancel is not None and cancel.is_set():
                self._cancel(request_id, call)
            return call.cancelled

        try:
            if cancelled():
                return _failure("cancelled", "已在派发前取消桌面操作。")
            check_json(data, computer=True)
            body = json.dumps(
                data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            size = len(body)
            direct = len(encode_frame({**header, "data": {}})) - 2 + size
            chunked = direct > CONTROL_LINE_BYTES
            if (chunked or call.method not in _CONTROL) and not await self._reserve(
                call, _charge(size) if chunked else direct
            ):
                return _exhausted()
            if cancelled():
                return _failure("cancelled", "已在派发前取消桌面操作。")
            call.sent = True
            if not chunked:
                call.submitted = True
                # Dispatch the exact validated bytes, including when admission
                # above had to await the Cell's working-data owner.
                self._send({**header, "data": json.loads(body)})
            else:
                self._send(
                    {
                        **header,
                        "transfer": {
                            "purpose": "request",
                            "bytes": size,
                            "encoding": "base64-json-utf8",
                        },
                    }
                )
                await self._flush()
                offset = 0
                while offset < size and not cancelled():
                    frame = {
                        "type": "computer-chunk",
                        "requestId": request_id,
                        "offset": offset,
                        "value": "",
                    }
                    capacity = 3 * (
                        (CONTROL_LINE_BYTES - len(encode_frame(frame))) // 4
                    )
                    part = memoryview(body)[offset : offset + capacity]
                    frame["value"] = base64.b64encode(part).decode()
                    self._send(frame)
                    offset += len(part)
                    await self._flush()
                if not cancelled():
                    call.submitted = True
                    self._send(
                        {
                            "type": "computer-request",
                            "requestId": request_id,
                            "complete": True,
                        }
                    )
            await self._flush()
            reply = await call.reply
            if reply is None:
                raise ConnectionError(_STOPPED)
            return reply
        finally:
            # A disconnect may arrive while the reader is still acquiring a
            # response reservation. Settle it before releasing the real charge.
            async with call.reservation:
                self._pending.pop(request_id, None)
                if call.charge and call.budget is not None:
                    await call.budget.release_data(call.cell_id, call.charge)

    async def accept(self, frame: dict) -> None:
        """Accept only parent-to-kernel frames. Invalid input closes the RPCs."""
        try:
            await self._accept(frame)
        except Exception:
            self.close()
            raise ValueError("invalid computer control frame") from None

    async def _accept(self, frame: dict) -> None:
        _check(not self._closed)
        if frame["type"] == "computer-stop":
            _check(
                set(frame) == {"type", "sessionId", "reason"}
                and type(frame["reason"]) is str
                and frame["reason"].strip()
            )
            session_id = require_id(frame["sessionId"], "session")
            for request_id, call in self._pending.items():
                if (
                    call.session_id == session_id
                    and not call.submitted
                    and call.method not in _CONTROL
                    and call.method != "status"
                ):
                    self._cancel(request_id, call)
            for callback in tuple(self._stops):
                callback(session_id, frame["reason"])
            return

        request_id = require_id(frame["requestId"], "request")
        call = self._pending[request_id]
        _check(
            call.sent and (call.submitted or call.cancelled) and not call.reply.done()
        )
        transfer = call.transfer
        if frame["type"] == "computer-chunk":
            _check(transfer is not None)
            transfer.append(frame)
            return
        _check(frame["type"] == "computer-result")
        if transfer is not None:
            _check(
                set(frame) - {"effect", "held"} == {"type", "requestId", "complete"}
                and frame["complete"] is True
                and transfer.offset == transfer.size
            )
            reply = (
                _exhausted(result=True)
                if transfer.buffer is None
                else json.loads(transfer.buffer.decode())
            )
            for field_name in ("effect", "held"):
                if field_name in frame:
                    _check(field_name not in reply)
                    reply[field_name] = frame[field_name]
        elif "transfer" in frame:
            spec = frame["transfer"]
            _check(
                set(frame) == {"type", "requestId", "transfer"}
                and type(spec) is dict
                and set(spec) == {"purpose", "bytes", "encoding"}
                and spec["purpose"] == "result"
                and spec["encoding"] == "base64-json-utf8"
                and type(spec["bytes"]) is int
                and spec["bytes"] > 0
            )
            size = spec["bytes"]
            admitted = await self._reserve(call, _charge(size))
            # If the VM has filled meanwhile, validate and drain without
            # storing any chunks. Never let a late tail collide with a new call.
            call.transfer = _Transfer(size, bytearray(size) if admitted else None)
            return
        else:
            reply = {
                key: value
                for key, value in frame.items()
                if key not in ("type", "requestId")
            }

        _check(
            type(reply) is dict
            and not {"type", "requestId", "transfer"}.intersection(reply)
            and type(reply.get("ok")) is bool
        )
        if not reply["ok"]:
            error = reply["error"]
            _check(
                type(error) is dict
                and type(error["message"]) is str
                and error["message"].strip()
                and type(error["code"]) is str
                and error["code"]
            )
            _check(call.submitted or error["code"] == "cancelled")
        else:
            _check(call.submitted and "error" not in reply)
        check_json(reply, computer=True)
        if (
            transfer is None
            and call.method not in _CONTROL
            and not await self._reserve(call, len(encode_frame(frame)))
        ):
            reply = {
                **_exhausted(result=True),
                **{key: reply[key] for key in ("effect", "held") if key in reply},
            }
        if not call.reply.done():
            call.reply.set_result(reply)
