"""One Cell output occurrence goes to the launch result or the input queue."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pulsara_agent.code_mode.contracts import CodeModeOutputLease
from pulsara_agent.ports.terminal_observation import CellOutputContent

from pulsara_agent.conversation_kernel.host import KernelHostSession
from pulsara_agent.conversation_kernel.steer import PromptIngressConfirmationKind
from pulsara_agent.identity import random_id
from psycopg.rows import dict_row


def output_lease(cell, turn, attempt, sequence, text):
    record = {"kind": "log", "content": [{"type": "text", "value": text}]}
    content = CellOutputContent(cell, turn, attempt, sequence, record)
    return CodeModeOutputLease(
        cell,
        turn,
        attempt,
        sequence,
        content.record,
        object(),
        datetime.now(timezone.utc),
        content=content,
    )


@pytest.mark.parametrize("commit_ack_lost", [False, True])
def test_record_is_retained_until_original_queue_admission_is_confirmed(
    commit_ack_lost,
):
    async def run():
        cell_id = random_id("cell")
        source_turn = random_id("turn")
        attempt = random_id("attempt")
        leases = [
            output_lease(cell_id, source_turn, attempt, index, "same")
            for index in (1, 2)
        ]
        committed = {}
        calls = []
        released = []

        class IO:
            async def run(self, operation, *args, **kwargs):
                return await operation(*args, **kwargs)

        async def confirm(*, candidate, **kwargs):
            return SimpleNamespace(
                kind=PromptIngressConfirmationKind.FULL_COMPATIBLE
                if candidate.queue_item_id in committed
                else PromptIngressConfirmationKind.NONE
            )

        async def enqueue(guard, *, candidate, **kwargs):
            calls.append(candidate.queue_item_id)
            assert candidate.content.record_sequence == len(committed) + 1
            committed[candidate.queue_item_id] = candidate
            if commit_ack_lost and len(committed) == 1:
                raise ConnectionError("COMMIT succeeded; acknowledgement lost")

        async def lease(cell_id):
            return leases[0]

        async def acknowledge(item, *, accepted=True):
            assert accepted and item is leases[0]
            assert len(committed) >= item.record_sequence
            released.append(item.record_sequence)
            leases.pop(0)
            if not leases:
                host._closing = True

        host = SimpleNamespace(
            session_id=random_id("session"),
            host_session_id=random_id("host"),
            workspace=SimpleNamespace(workspace_key=random_id("workspace")),
            _lease=SimpleNamespace(guard=object()),
            _io=IO(),
            _closing=False,
            _cell_output_wake=asyncio.Event(),
            _queue_wake=asyncio.Event(),
            _canonical_deadline=lambda: 999999999999,
            repository=SimpleNamespace(
                confirm_cell_output_ingress=confirm, enqueue_cell_output=enqueue
            ),
            _code_mode=SimpleNamespace(
                pending_output_cells=lambda: (cell_id,) if leases else (),
                lease_output=lease,
                acknowledge_output=acknowledge,
                output_delivery_allowed=lambda item: True,
            ),
        )
        host._cell_output_wake.set()
        await asyncio.wait_for(KernelHostSession._cell_output_delivery_loop(host), 2)
        assert released == [1, 2]
        assert len(calls) == len(set(calls)) == 2
        assert len(committed) == 2
        assert [
            item.content.storage_parts[0]["value"] for item in committed.values()
        ] == ["same", "same"]

    asyncio.run(run())


@pytest.mark.postgres
@pytest.mark.parametrize("source_file", [False, True])
def test_short_cell_outputs_reach_the_very_next_request_once(
    tmp_path, monkeypatch, stage2_migrated_postgres_database, source_file,
):
    from pulsara_agent.llm.input import MessageRole, PromptContent, text_part_values
    from tests.support.dogfood_results import _tool_trace
    from tests.test_agent_code_mode_execution import _formal_cell_rows
    from pulsara_agent.primitives.permission import PermissionMode
    from tests.support.round3 import CallbackScriptedKernelModel
    from tests.test_round4_plan_host import _open_test_session, _text, _tool_call
    import json

    async def run():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        outputs = [random_id("block"), random_id("block")]
        program = f"console.log({json.dumps(outputs[0])}); console.log({json.dumps(outputs[0])}); return {json.dumps(outputs[1])};"
        calls = []

        async def stream(request):
            calls.append(request)
            args = ({"target": {"kind": "PATH", "path": "launch.js"}}
                    if source_file else {"code": program})
            events = (_tool_call("exec_cell", random_id("call"), args)
                      if len(calls) == 1 else _text("done"))
            for event in events:
                yield event

        core, host = await _open_test_session(
            tmp_path=tmp_path, model=CallbackScriptedKernelModel(stream),
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
            monkeypatch=monkeypatch,
        )
        try:
            (host.workspace.workspace_root / "launch.js").write_text(program)
            await host.run_turn(
                PromptContent.text("run the script"), command_id=random_id("command"),
                requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
            )
            assert len(calls) == 2
            visible = [(message.role, line) for message in calls[1].compiled_input.messages
                       for text in text_part_values(message.content)
                       for line in text.splitlines() if line in outputs]
            assert visible == [(MessageRole.TOOL_RESULT, value)
                               for value in (outputs[0], outputs[0], outputs[1])]
            (launch,) = _tool_trace(host)
            assert launch["result"]["meta"] == {
                "status": "SUCCESS", "cell_status": "completed", "pending_calls": 0,
            }
            assert not _formal_cell_rows(host)
        finally:
            await core.shutdown()

    asyncio.run(run())


@pytest.mark.postgres
@pytest.mark.parametrize("case", ["running", "preparing", "undefined", "failure", "large"])
def test_launch_cut_owns_only_the_ready_prefix(
    tmp_path, monkeypatch, stage2_migrated_postgres_database, case,
):
    import json
    from pulsara_agent.llm.input import MessageRole, PromptContent, text_part_values
    from pulsara_agent.primitives.permission import PermissionMode
    from tests.support.dogfood_results import _tool_trace
    from tests.support.round3 import CallbackScriptedKernelModel
    from tests.test_agent_code_mode_execution import _formal_cell_rows, _native_fields
    from tests.test_round4_plan_host import _open_test_session, _text, _tool_call

    async def run():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        first, second, final = (random_id("block") for _ in range(3))
        gate = asyncio.Event()
        waiting = asyncio.Event()
        script = f"console.log({json.dumps(first)});"
        if case == "running":
            script += """await tools.exec_process({
              command:"while [ ! -f release-cell ]; do sleep 0.01; done",yield_time_ms:30000});"""
        if case == "failure":
            script += f"throw new Error({json.dumps(second)});"
        elif case == "undefined":
            script += "return undefined;"
        elif case == "large":
            script += 'console.log("x".repeat(50000)); return ' + json.dumps(final)
        else:
            script += f"console.log({json.dumps(second)}); return {json.dumps(final)};"
        requests = []

        async def stream(request):
            requests.append(request)
            if len(requests) == 1:
                events = _tool_call("exec_cell", random_id("call"), {"code": script})
            elif len(requests) == 2 and case in ("running", "preparing"):
                launch, = (m for m in request.compiled_input.messages if m.role is MessageRole.TOOL_RESULT)
                fields = _native_fields(text_part_values(launch.content)[0])
                if case == "preparing":
                    assert waiting.is_set()
                gate.set()
                (tmp_path / "release-cell").touch()
                events = _tool_call("manage_cell", random_id("call"), {
                    "target": fields["target"], "action": "wait", "yield_time_ms": 30000,
                })
            else:
                events = _text("done")
            for event in events:
                yield event

        core, host = await _open_test_session(
            tmp_path=tmp_path, model=CallbackScriptedKernelModel(stream),
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
            monkeypatch=monkeypatch,
        )

        async def prepare(lease):
            if lease.record_sequence == 2:
                waiting.set()
                await gate.wait()
            return await host._prepare_cell_output_content(lease)

        if case == "preparing":
            host._code_mode.set_output_preparer(prepare, quote=host._quote_cell_output_content)
        try:
            await host.run_turn(PromptContent.text("run"), command_id=random_id("command"),
                                requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS)
            trace = _tool_trace(host)
            (launch,) = (r["result"] for r in trace if r["tool_name"] == "exec_cell")
            meta = launch["meta"]
            assert meta["status"] == "SUCCESS"
            assert meta["cell_status"] == {"running":"running", "failure":"failed"}.get(case, "completed")
            content = launch["content"]
            assert content[1] == {"type":"text", "value":first}
            if case in ("preparing", "running"):
                assert len(content) == 2
                (wait,) = (r["result"] for r in trace if r["tool_name"] == "manage_cell")
                assert wait["meta"]["cell_status"] == "completed"
                assert wait["target"] == launch["target"]
                async with asyncio.timeout(10):
                    while True:
                        rows = await asyncio.to_thread(_formal_cell_rows, host)
                        if len(rows) >= 2 and all(row["status"] == "CONSUMED" for row, _ in rows):
                            break
                        await asyncio.sleep(.01)
                assert [(row["source_record_sequence"], record["kind"], record["text"])
                        for row, record in rows] == [(2, "log", second), (3, "return", final)]
            else:
                assert not _formal_cell_rows(host)
                if case == "failure":
                    assert json.loads(content[3]["value"])["message"] == second
                elif case == "large":
                    from pulsara_agent.conversation_kernel.native_tool_delivery import tool_result_segments
                    from pulsara_agent.conversation_kernel.tool_outputs import PostgresToolOutputReadPort
                    assert content[-1]["value"] == final
                    port = PostgresToolOutputReadPort(host.repository.connection_provider,
                        session_id=host.session_id, workspace_id=host.workspace.workspace_key)
                    decision, = requests[1].compiled_input.tool_result_decisions
                    saved = port.read_result({"kind":"SESSION_ENTRY", "entry_id":decision.result_entry_id})
                    page = port.select_native_page(saved, position=(0,0))
                    pages = []
                    while True:
                        pages.append(page.body)
                        if not page.next:
                            break
                        continuation = port.read_native_page(page.next)
                        page = port.select_native_page(continuation.source, position=continuation.position)
                    assert len(pages) > 1
                    assert "".join(pages) == "".join(seg.text for seg in tool_result_segments(launch))
                else:
                    assert len(content) == 2
        finally:
            gate.set()
            (tmp_path / "release-cell").touch()
            await core.shutdown()

    asyncio.run(run())


@pytest.mark.postgres
@pytest.mark.parametrize("source_file", [False, True])
def test_real_host_cell_records_reach_queue_and_canonical_without_wait(
    tmp_path,
    monkeypatch,
    stage2_migrated_postgres_database,
    source_file,
):
    from time import monotonic
    from pulsara_agent.llm.input import PromptContent
    from pulsara_agent.primitives.permission import PermissionMode
    from pulsara_agent.storage.postgres_connection_provider import (
        PostgresConnectionLane,
    )
    from tests.support.round3 import CallbackScriptedKernelModel
    from tests.test_round4_plan_host import _open_test_session, _text, _tool_call

    async def run():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        calls = 0
        code = (
            'await tools.exec_process({command:"while [ ! -f release-cell ]; do sleep 0.01; done",yield_time_ms:1000});'
            "console.log('same'); console.log('same');"
        )

        async def stream(request):
            nonlocal calls
            calls += 1
            events = (
                _tool_call(
                    "exec_cell",
                    random_id("call"),
                    {"target": {"kind": "PATH", "path": "program.js"}, "yield_time_ms": 0}
                    if source_file
                    else {"code": code, "yield_time_ms": 0},
                )
                if calls == 1
                else _text("root done")
            )
            for event in events:
                yield event

        core, host = await _open_test_session(
            tmp_path=tmp_path,
            model=CallbackScriptedKernelModel(stream),
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
            monkeypatch=monkeypatch,
        )
        (host.workspace.workspace_root / "program.js").write_text(
            "/*" + "x" * (6 << 20) + "*/" + code
        )
        try:
            first = await host.run_turn(
                PromptContent.text("run a program"),
                command_id=random_id("command"),
                requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
            )
            assert first.final_text == "root done"
            (host.workspace.workspace_root / "release-cell").write_text("ready")
            async with asyncio.timeout(20):
                while True:
                    with host.repository.connection_provider.connection(
                        lane=PostgresConnectionLane.INSPECTOR,
                        deadline_monotonic=monotonic() + 20,
                    ) as connection:
                        rows = connection.execute(
                            "SELECT q.id,q.queue_sequence,q.status,e.entry_kind,q.source_cell_id,q.source_record_sequence,q.cell_output_kind,e.id "
                            "FROM pulsara_v3.prompt_queue_items q LEFT JOIN pulsara_v3.transcript_entries e "
                            "ON e.session_id=q.session_id AND e.id=q.consumed_entry_id "
                            "WHERE q.session_id=%s AND q.input_origin='CELL_OUTPUT' ORDER BY q.queue_sequence",
                            (host.session_id,),
                        ).fetchall()
                    if (
                        len(rows) == 2
                        and all(row[2] == "CONSUMED" for row in rows)
                        and calls >= 3
                    ):
                        break
                    await asyncio.sleep(0.01)
            assert len({row[0] for row in rows}) == 2
            assert rows[0][1] < rows[1][1]
            assert [row[3] for row in rows] == [
                "TERMINAL_OBSERVATION",
                "TERMINAL_OBSERVATION",
            ]
            assert len({row[4] for row in rows}) == 1
            assert [row[5] for row in rows] == [1, 2]
            assert [row[6] for row in rows] == ["log", "log"]
            from pulsara_agent.conversation_kernel.content_parts import (
                read_content_parts,
            )

            with host.repository.connection_provider.connection(
                lane=PostgresConnectionLane.INSPECTOR,
                row_factory=dict_row,
                deadline_monotonic=monotonic() + 20,
            ) as connection:
                texts = [
                    read_content_parts(connection, entry_id=row[7])[0].value
                    for row in rows
                ]
            assert texts == ["same", "same"]
            assert (
                calls >= 3
            )  # Original tool call/final and autonomous output processing.
        finally:
            (host.workspace.workspace_root / "release-cell").write_text("ready")
            await core.shutdown()

    asyncio.run(run())


@pytest.mark.postgres
def test_active_root_consumes_two_cell_inputs_at_one_safe_point(
    tmp_path,
    monkeypatch,
    stage2_migrated_postgres_database,
):
    from time import monotonic
    from pulsara_agent.llm.input import PromptContent, text_part_values
    from pulsara_agent.primitives.permission import PermissionMode
    from pulsara_agent.storage.postgres_connection_provider import (
        PostgresConnectionLane,
    )
    from tests.support.round3 import CallbackScriptedKernelModel
    from tests.test_round4_plan_host import _open_test_session, _text, _tool_call

    async def run():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        calls = []
        host = None

        def rows():
            with host.repository.connection_provider.connection(
                lane=PostgresConnectionLane.INSPECTOR,
                deadline_monotonic=monotonic() + 20,
            ) as connection:
                return connection.execute(
                    "SELECT delivery_mode,target_turn_id,status,consumed_entry_id "
                    "FROM pulsara_v3.prompt_queue_items WHERE session_id=%s AND input_origin='CELL_OUTPUT' "
                    "ORDER BY queue_sequence",
                    (host.session_id,),
                ).fetchall()

        async def stream(request):
            calls.append(request)
            if len(calls) == 1:
                events = _tool_call(
                    "exec_cell",
                    random_id("call"),
                    {
                        "yield_time_ms": 0,
                        "code": "await tools.exec_process({command:\"while [ ! -f release-active ]; do sleep 0.01; done\",yield_time_ms:1000}); console.log('first'); console.log('second');"
                    },
                )
            elif len(calls) == 2:
                (host.workspace.workspace_root / "release-active").write_text("ready")
                async with asyncio.timeout(15):
                    while len(rows()) != 2:
                        await asyncio.sleep(0.01)
                assert all(
                    row[0] == "STEER_ACTIVE_TURN" and row[2] == "PENDING"
                    for row in rows()
                )
                events = _text("unread final cannot end this turn")
            else:
                events = _text("both read")
            for event in events:
                yield event

        core, host = await _open_test_session(
            tmp_path=tmp_path,
            model=CallbackScriptedKernelModel(stream),
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
            monkeypatch=monkeypatch,
        )
        try:
            result = await host.run_turn(
                PromptContent.text("run and report"),
                command_id=random_id("command"),
                requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
            )
            assert result.final_text == "both read"
            assert len(calls) == 3
            final_rows = rows()
            assert len(final_rows) == 2
            assert len({row[1] for row in final_rows}) == 1
            assert all(row[2] == "CONSUMED" for row in final_rows)
            assert len({row[3] for row in final_rows}) == 2
            wire_texts = [
                text
                for message in calls[-1].compiled_input.messages
                for text in text_part_values(message.content)
            ]
            assert [text for text in wire_texts if text in {"first", "second"}] == [
                "first",
                "second",
            ]
        finally:
            await core.shutdown()

    asyncio.run(run())


@pytest.mark.parametrize(
    "confirmation_kind",
    [PromptIngressConfirmationKind.NONE, PromptIngressConfirmationKind.CONFLICT],
)
def test_proven_permanent_output_failure_rejects_instead_of_acknowledging(
    confirmation_kind,
):
    from pulsara_agent.conversation_kernel.repository import ConversationKernelConflict

    async def run():
        class IO:
            async def run(self, method, **kwargs):
                return await method(**kwargs)

        lease = SimpleNamespace(
            cell_id=random_id("cell"),
            source_exec_attempt_id=random_id("attempt"),
            source_turn_id=random_id("turn"),
            record_sequence=1,
        )
        candidate = SimpleNamespace(queue_item_id=random_id("queue"))
        host = SimpleNamespace(
            _io=IO(),
            _queue_wake=asyncio.Event(),
            _canonical_deadline=lambda: 999999999,
            repository=SimpleNamespace(
                confirm_cell_output_ingress=AsyncMock(
                    return_value=SimpleNamespace(kind=confirmation_kind)
                )
            ),
            _code_mode=SimpleNamespace(
                acknowledge_output=AsyncMock(), reject_output_delivery=AsyncMock()
            ),
        )
        conflict = ConversationKernelConflict("source/content conflict")
        assert await KernelHostSession._settle_cell_output_failure(
            host,
            lease,
            candidate,
            conflict,
        )
        host._code_mode.acknowledge_output.assert_not_awaited()
        args = host._code_mode.reject_output_delivery.await_args.args
        assert args[0] is lease and args[1].code == "output_delivery_rejected"
        assert str(conflict) in str(args[1])

    asyncio.run(run())


def test_unknown_output_failure_cannot_be_mistaken_for_rejection_or_ack():
    async def run():
        class IO:
            async def run(self, method, **kwargs):
                return await method(**kwargs)

        failed_confirmation = ConnectionError("cannot confirm COMMIT")
        lease = object()
        host = SimpleNamespace(
            _io=IO(),
            _queue_wake=asyncio.Event(),
            _canonical_deadline=lambda: 999999999,
            repository=SimpleNamespace(
                confirm_cell_output_ingress=AsyncMock(
                    side_effect=[
                        failed_confirmation,
                        SimpleNamespace(
                            kind=PromptIngressConfirmationKind.FULL_COMPATIBLE
                        ),
                    ]
                )
            ),
            _code_mode=SimpleNamespace(
                acknowledge_output=AsyncMock(), reject_output_delivery=AsyncMock()
            ),
        )
        with pytest.raises(ConnectionError) as caught:
            await KernelHostSession._settle_cell_output_failure(
                host, lease, object(), ValueError("write interrupted")
            )
        assert caught.value is failed_confirmation
        host._code_mode.acknowledge_output.assert_not_awaited()
        host._code_mode.reject_output_delivery.assert_not_awaited()
        assert await KernelHostSession._settle_cell_output_failure(
            host, lease, object(), ValueError("write interrupted")
        )
        host._code_mode.acknowledge_output.assert_awaited_once_with(lease)
        host._code_mode.reject_output_delivery.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("commit_won", [False, True])
def test_stop_after_unconfirmed_write_uses_original_commit_outcome(commit_won):
    from types import MethodType

    async def run():
        lease = output_lease(
            random_id("cell"), random_id("turn"), random_id("attempt"), 1, "one"
        )
        committed = set()
        pending = [lease]
        stopped = False
        dispositions = []
        calls = []

        class IO:
            async def run(self, method, *args, **kwargs):
                return await method(*args, **kwargs)

        async def confirm(*, candidate, **kwargs):
            return SimpleNamespace(
                kind=PromptIngressConfirmationKind.FULL_COMPATIBLE
                if candidate.queue_item_id in committed
                else PromptIngressConfirmationKind.NONE
            )

        async def enqueue(guard, *, candidate, **kwargs):
            nonlocal stopped
            calls.append(candidate.queue_item_id)
            if commit_won:
                committed.add(candidate.queue_item_id)
            stopped = True
            raise ConnectionError("write result unknown at Cell Stop")

        async def lease_output(_):
            return lease

        async def acknowledge(item, *, accepted=True):
            assert item is lease
            dispositions.append(accepted)
            pending.clear()
            host._closing = True

        host = SimpleNamespace(
            session_id=random_id("session"),
            host_session_id=random_id("host"),
            workspace=SimpleNamespace(workspace_key=random_id("workspace")),
            _lease=SimpleNamespace(guard=object()),
            _io=IO(),
            _closing=False,
            _cell_output_wake=asyncio.Event(),
            _queue_wake=asyncio.Event(),
            _canonical_deadline=lambda: 999999999999,
            repository=SimpleNamespace(
                confirm_cell_output_ingress=confirm, enqueue_cell_output=enqueue
            ),
            _code_mode=SimpleNamespace(
                pending_output_cells=lambda: (lease.cell_id,) if pending else (),
                lease_output=lease_output,
                acknowledge_output=acknowledge,
                output_delivery_allowed=lambda _: not stopped,
                reject_output_delivery=AsyncMock(),
            ),
        )
        host._settle_cell_output_failure = MethodType(
            KernelHostSession._settle_cell_output_failure, host
        )
        host._cell_output_wake.set()
        await asyncio.wait_for(KernelHostSession._cell_output_delivery_loop(host), 2)
        assert len(calls) == 1
        assert dispositions == [commit_won]
        assert len(committed) == int(commit_won)
        host._code_mode.reject_output_delivery.assert_not_awaited()

    asyncio.run(run())
