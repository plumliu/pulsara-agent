"""Private desktop pipe, using no database, native permission or real desktop."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from pulsara_agent.code_mode.contracts import CodeModeError, CodeModeLimits
from pulsara_agent.computer_use.runtime import ComputerRuntime
from pulsara_agent.computer_use.transport import (
    CONTROL_LINE_BYTES,
    DesktopComputerHost,
    encode_frame,
)
from pulsara_agent.identity import is_valid_id, random_id


def request(**changes):
    return {
        "session_id": random_id("session"),
        "cell_id": random_id("cell"),
        "call_id": random_id("call"),
        "method": "status",
        "data": {},
        **changes,
    }


def result(frame, **body):
    return {"type": "computer-result", "requestId": frame["requestId"], **body}


def start(frame, body):
    return result(
        frame,
        transfer={
            "bytes": len(body),
            "purpose": "result",
            "encoding": "base64-json-utf8",
        },
    )


def chunk(frame, offset, part):
    return {
        "type": "computer-chunk",
        "requestId": frame["requestId"],
        "offset": offset,
        "value": base64.b64encode(part).decode(),
    }


class Budget:
    def __init__(self):
        self.charges = []
        self.releases = []

    async def retain_data(self, cell_id, size):
        self.charges.append((cell_id, size))
        return True

    async def release_data(self, cell_id, size):
        self.releases.append((cell_id, size))


def test_human_turn_is_a_one_way_kernel_notification_independent_of_cell_calls():
    async def exercise():
        outgoing = asyncio.Queue()
        host = DesktopComputerHost(outgoing.put_nowait)
        spec = request()
        session = spec["session_id"]
        runtime = ComputerRuntime(session_id=session, host=host)
        task = asyncio.create_task(host.request(**spec))
        header = await outgoing.get()
        runtime.human_turn_started()
        frame = outgoing.get_nowait()
        assert frame == {"type": "computer-human-turn", "sessionId": session}
        assert not task.done()
        await host.accept(result(header, ok=True, connected=True))
        assert await task == {"ok": True, "connected": True}
        assert not host._pending
        with pytest.raises(ValueError):
            await host.accept(frame)
        runtime.human_turn_started()
        assert outgoing.empty()

    asyncio.run(exercise())


def test_chat_can_start_a_turn_without_a_desktop_or_after_pipe_loss():
    def disconnected(frame):
        raise BrokenPipeError

    session = random_id("session")
    ComputerRuntime(session_id=session).human_turn_started()
    host = DesktopComputerHost(disconnected)
    stops = []
    host.subscribe_stop(lambda *args: stops.append(args))
    runtime = ComputerRuntime(session_id=session, host=host)
    runtime.human_turn_started()
    runtime.human_turn_started()
    assert stops == [(None, "disconnected")]


def test_concurrent_utf8_chunk_streams_stop_and_reservation_release():
    async def exercise():
        outgoing = asyncio.Queue()
        budget = Budget()
        stops = []
        host = DesktopComputerHost(outgoing.put_nowait)
        unsubscribe = host.subscribe_stop(lambda *args: stops.append(args))
        text = "星球 🪐\n" * CONTROL_LINE_BYTES
        large = request(method="typeText", data={"text": text})
        sending = asyncio.create_task(host.request(**large, budget=budget))
        header = await outgoing.get()
        assert is_valid_id(header["requestId"], "request")
        assert header["sessionId"] == large["session_id"]
        assert header["cellId"] == large["cell_id"]
        assert header["callId"] == large["call_id"]
        assert header["method"] == large["method"]
        assert header["transfer"]["encoding"] == "base64-json-utf8"
        assert header["transfer"]["purpose"] == "request"
        querying = asyncio.create_task(host.request(**request()))
        body = bytearray()
        while True:
            message = await outgoing.get()
            assert len(encode_frame(message)) <= CONTROL_LINE_BYTES
            if message.get("method") == "status":
                await host.accept(result(message, ok=True, connected=True))
                assert await querying == {"ok": True, "connected": True}
                continue
            assert message["requestId"] == header["requestId"]
            if message["type"] == "computer-request":
                assert message["complete"] is True
                break
            assert message["type"] == "computer-chunk"
            assert message["offset"] == len(body)
            body.extend(base64.b64decode(message["value"], validate=True))
        assert len(body) == header["transfer"]["bytes"]
        assert json.loads(body) == large["data"]
        assert querying.done() and not sending.done()

        reply = {
            "ok": True,
            "pngBase64": base64.b64encode(bytes(body)).decode(),
            "label": text,
        }
        payload = encode_frame(reply)[:-1]
        await host.accept(start(header, payload))
        assert len(budget.charges) == 2
        assert not budget.releases
        await host.accept(
            {
                "type": "computer-stop",
                "sessionId": large["session_id"],
                "reason": "locked",
            }
        )
        assert stops == [(large["session_id"], "locked")]
        unsubscribe()
        stride = CONTROL_LINE_BYTES // 2
        for offset in range(0, len(payload), stride):
            await host.accept(chunk(header, offset, payload[offset : offset + stride]))
        assert not sending.done()
        await host.accept(result(header, complete=True))
        assert await sending == reply
        assert budget.releases == [
            (large["cell_id"], sum(size for _, size in budget.charges))
        ]
        host.close()
        assert len(stops) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("interrupt", ["upload", "stop", "explicit", "task", "eof"])
def test_cancel_or_disconnect_preserves_one_native_settlement(interrupt):
    async def exercise():
        outgoing = asyncio.Queue()
        cancel = asyncio.Event()
        stops = []
        host = DesktopComputerHost(outgoing.put_nowait)
        host.subscribe_stop(lambda *args: stops.append(args))
        budget = Budget()
        uploading = interrupt in {"upload", "stop"}
        data = {"text": "a" * CONTROL_LINE_BYTES} if uploading else {}
        task = asyncio.create_task(
            host.request(
                **request(method="typeText", data=data), cancel=cancel, budget=budget
            )
        )
        header = await outgoing.get()
        if interrupt == "eof":
            host.close()
            with pytest.raises(ConnectionError):
                await task
            with pytest.raises(ConnectionError):
                await host.request(**request())
            assert outgoing.empty()
        else:
            if interrupt == "task":
                task.cancel()
            elif interrupt == "stop":
                await host.accept(
                    {
                        "type": "computer-stop",
                        "sessionId": header["sessionId"],
                        "reason": "locked",
                    }
                )
            else:
                cancel.set()
            message = await outgoing.get()
            assert message == {
                "type": "computer-cancel",
                "requestId": header["requestId"],
            }
            if interrupt == "task":
                task.cancel()
                await asyncio.sleep(0)
            assert not task.done()
            reply = {
                "ok": False,
                "error": {"code": "cancelled", "message": "已取消"},
                "effect": {"dispatch": "none" if uploading else "partial"},
                "held": [],
            }
            await host.accept(result(header, **reply))
            if interrupt == "task":
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                assert await task == reply
            assert outgoing.empty()
        host.close()
        expected = [(header["sessionId"], "locked")] if interrupt == "stop" else []
        assert stops == [*expected, (None, "disconnected")]
        assert sum(size for _, size in budget.releases) == sum(
            size for _, size in budget.charges
        )

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "duplicate",
        "overrun",
        "alien",
        "encoding",
        "base64",
        "offset",
        "broken",
    ],
)
def test_partial_or_misowned_transfer_fails_without_replay(case):
    async def exercise():
        outgoing = asyncio.Queue()
        budget = Budget()
        host = DesktopComputerHost(outgoing.put_nowait)
        task = asyncio.create_task(host.request(**request(), budget=budget))
        header = await outgoing.get()
        body = b'{"ok":true}'
        if case == "encoding":
            invalid = start(header, body)
            invalid["transfer"]["encoding"] = "raw"
        else:
            await host.accept(start(header, body))
            await host.accept(chunk(header, 0, body[:2]))
            invalid = {
                "missing": result(header, complete=True),
                "duplicate": chunk(header, 0, body[:2]),
                "overrun": chunk(header, 2, body),
                "alien": chunk({"requestId": random_id("request")}, 2, body[2:]),
                "base64": {**chunk(header, 2, body[2:]), "value": "!!!!!"},
                "offset": chunk(header, 3, body[2:]),
                "broken": result(header, ok=True),
            }[case]
        with pytest.raises(ValueError):
            await host.accept(invalid)
        with pytest.raises(ConnectionError):
            await task
        assert outgoing.empty()
        assert sum(size for _, size in budget.releases) == sum(
            size for _, size in budget.charges
        )

    asyncio.run(exercise())


def test_resource_exhaustion_drains_rejected_transfer_then_recovers():
    async def exercise():
        outgoing = asyncio.Queue()
        # Use a smaller simultaneous working set to exercise real reservation
        # contention without filling the production 32 MiB / 128 MiB profile.
        limits = CodeModeLimits(
            cell_bytes=CONTROL_LINE_BYTES, host_bytes=CONTROL_LINE_BYTES
        )
        host = DesktopComputerHost(outgoing.put_nowait, limits=limits)
        rejected = await host.request(**request(data={"text": "x" * limits.cell_bytes}))
        assert rejected["error"]["code"] == "resource_exhausted" and outgoing.empty()
        task = asyncio.create_task(host.request(**request()))
        header = await outgoing.get()
        body = encode_frame({"ok": True, "value": "x" * limits.cell_bytes})
        await host.accept(start(header, body))
        stride = CONTROL_LINE_BYTES // 2
        for offset in range(0, len(body), stride):
            await host.accept(chunk(header, offset, body[offset : offset + stride]))
        await host.accept(
            result(header, complete=True, effect={"dispatch": "partial"}, held=[])
        )
        failure = await task
        assert failure["error"]["code"] == "resource_exhausted"
        assert failure["effect"] == {"dispatch": "partial"} and failure["held"] == []
        for _ in range(4):
            task = asyncio.create_task(host.request(**request()))
            await host.accept(result(await outgoing.get(), ok=True))
            assert await task == {"ok": True}
        host.close()

    asyncio.run(exercise())


def test_release_remains_reachable_when_vm_data_admission_fails():
    class Full(Budget):
        async def retain_data(self, cell_id, size):
            return False

    async def exercise():
        outgoing = asyncio.Queue()
        host = DesktopComputerHost(outgoing.put_nowait)
        full = Full()
        rejected = await host.request(**request(method="click"), budget=full)
        assert rejected["error"]["code"] == "resource_exhausted" and outgoing.empty()
        operation = asyncio.create_task(
            host.request(**request(method="releaseAll"), budget=full)
        )
        header = await outgoing.get()
        assert header["method"] == "releaseAll"
        await host.accept(result(header, ok=True, held=[]))
        assert await operation == {"ok": True, "held": []}
        assert full.releases == []
        host.close()

    asyncio.run(exercise())


def test_disconnect_joins_response_admission_before_releasing_only_owned_bytes():
    class Paused(Budget):
        async def retain_data(self, cell_id, size):
            if self.charges:
                entered.set()
                await release.wait()
                return False
            return await super().retain_data(cell_id, size)

    async def exercise():
        outgoing = asyncio.Queue()
        budget = Paused()
        host = DesktopComputerHost(outgoing.put_nowait)
        task = asyncio.create_task(host.request(**request(), budget=budget))
        header = await outgoing.get()
        reading = asyncio.create_task(host.accept(start(header, b'{"ok":true}')))
        await entered.wait()
        host.close()
        await asyncio.sleep(0)
        assert not budget.releases
        release.set()
        await reading
        with pytest.raises(ConnectionError):
            await task
        assert budget.charges == budget.releases

    entered, release = asyncio.Event(), asyncio.Event()
    asyncio.run(exercise())


def test_bad_identity_and_non_json_fields_cannot_emit():
    async def exercise():
        outgoing = []
        host = DesktopComputerHost(outgoing.append)
        with pytest.raises(ValueError):
            host.human_turn_started(random_id("cell"))
        for field in ("session_id", "cell_id", "call_id"):
            with pytest.raises(ValueError):
                await host.request(**request(**{field: random_id("request")}))
        for data in (
            {"x": float("nan")},
            {"x": 1 << 54},
            {"x": {"constructor": 1}},
            {"text": "\ud800"},
        ):
            with pytest.raises(CodeModeError):
                await host.request(**request(data=data))
        assert outgoing == []

    asyncio.run(exercise())
