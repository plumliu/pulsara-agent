"""Native control reads full source and observes existing Cell lifecycle facts."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pulsara_agent.code_mode.contracts import CodeModeError
from pulsara_agent.conversation_kernel import tool_runtime, tool_runtime_results
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.conversation_kernel.tool_surface import BuiltinExecutionPolicyRef
from pulsara_agent.identity import random_id
from pulsara_agent.model_input.contracts import ModelInputScopeKind
from pulsara_agent.tools.builtins.filesystem import ReadFileTool


def port(owner, **extra):
    value = object.__new__(DirectKernelToolPort)
    value._code_mode = owner
    for name, attribute in extra.items():
        setattr(value, name, attribute)
    return value


def test_exec_cell_freezes_complete_path_source_before_accepting_cell(tmp_path):
    source = "/*" + "x" * (6 << 20) + "*/ return 1;"
    (tmp_path / "program.js").write_text(source)
    cell = random_id("cell")
    attempt = random_id("attempt")
    turn = random_id("turn")
    admitted = SimpleNamespace(cell_id=cell, state="queued", pending_calls=0)
    returned = SimpleNamespace(cell_id=cell, state="running", pending_calls=1)
    owner = SimpleNamespace(start=AsyncMock(return_value=admitted),
                            wait_for_launch=AsyncMock(return_value=returned))
    freeze = AsyncMock()
    snapshot = SimpleNamespace(
        decision_available=False, tool_directory=SimpleNamespace(tool_specs=())
    )
    surface = port(
        owner,
        _tools={"read_file": ReadFileTool(tmp_path)},
        _code_mode_invoke=AsyncMock(),
        _code_mode_freeze_source=freeze,
    )
    result = asyncio.run(
        surface._invoke_code_mode_control(
            "exec_cell",
            {"target": {"kind": "PATH", "path": "program.js"}},
            SimpleNamespace(
                code_mode_snapshot=snapshot,
                code_cell_id=None,
                attempt_id=attempt,
                turn_id=turn,
            ),
        )
    )
    value = result.public_value()
    assert value["target"] == {"kind": "CELL", "cell_id": cell}
    assert value["meta"] == {"status": "SUCCESS", "cell_status": "running", "pending_calls": 1}
    assert value["content"] == []
    owner.wait_for_launch.assert_awaited_once_with(admitted, 2000)
    freeze.assert_awaited_once()
    owner.start.assert_awaited_once()
    assert freeze.await_args.kwargs == {"attempt_id": attempt, "source": source}
    assert owner.start.await_args.kwargs["source"] == source
    assert owner.start.await_args.kwargs["snapshot"] is snapshot
    (tmp_path / "program.js").write_text("return 2;")
    assert owner.start.await_args.kwargs["source"] == source


def test_cancelled_launch_observation_still_settles_the_admitted_cell():
    admitted = SimpleNamespace(cell_id=random_id("cell"), state="queued", pending_calls=0)
    running = SimpleNamespace(state="running", pending_calls=1)
    owner = SimpleNamespace(
        start=AsyncMock(return_value=admitted),
        wait_for_launch=AsyncMock(side_effect=asyncio.CancelledError),
        find_cell_snapshot=lambda cell_id: running if cell_id == admitted.cell_id else None,
    )
    surface = port(owner, _code_mode_invoke=AsyncMock(), _code_mode_freeze_source=AsyncMock())
    snapshot = SimpleNamespace(decision_available=False, tool_directory=SimpleNamespace(tool_specs=()))
    context = SimpleNamespace(code_mode_snapshot=snapshot, attempt_id=random_id("attempt"),
                              turn_id=random_id("turn"))
    result = asyncio.run(surface._invoke_code_mode_control(
        "exec_cell", {"code": "return 42", "yield_time_ms": 753}, context,
    ))
    assert result.caller_cancelled_while_running
    assert result.public_value() == {
        "target": {"kind": "CELL", "cell_id": admitted.cell_id},
        "meta": {"status": "SUCCESS", "cell_status": "running", "pending_calls": 1},
        "content": [],
    }
    owner.wait_for_launch.assert_awaited_once_with(admitted, 753)


def test_query_cells_has_complete_scope_and_exact_frozen_source():
    targets = [{"kind": "CELL", "cell_id": random_id("cell")} for _ in range(71)]
    rows = [
        {"target": t, "state": "running", "pending_calls": i}
        for i, t in enumerate(targets)
    ]

    def listing(*, max_items):
        assert max_items is None
        return {"cells": rows}

    source = "x" * (6 << 20)
    capture = SimpleNamespace(
        state="failed",
        pending_calls=2,
        source_exec_attempt_id=random_id("attempt"),
        error={"message": "actual failure"},
    )
    surface = port(
        SimpleNamespace(list_cell_snapshots=listing, find_cell_snapshot=lambda _: capture),
        _code_mode_read_source=AsyncMock(return_value=source),
    )
    context = SimpleNamespace(session_id=random_id("session"))
    result = asyncio.run(
        surface._invoke_code_mode_control("query_cells", {}, context)
    ).public_value()
    assert [p["value"] for p in result["content"]] == rows
    result = asyncio.run(
        surface._invoke_code_mode_control(
            "query_cells", {"target": targets[0]}, context
        )
    ).public_value()
    assert result["meta"] == {
        "status": "SUCCESS",
        "cell_status": "failed",
        "pending_calls": 2,
    }
    assert result["target"] == targets[0]
    diagnostic, program = result["content"]
    assert diagnostic["type"] == "text"
    assert capture.error["message"] in diagnostic["value"]
    assert program == {"type": "text", "value": source}
    assert surface._code_mode_read_source.await_args.kwargs == {
        "session_id": context.session_id,
        "attempt_id": capture.source_exec_attempt_id,
    }


def test_query_cells_returns_frozen_source_when_terminal_state_is_unconfirmed():
    target = {"kind": "CELL", "cell_id": random_id("cell")}
    session = random_id("session")
    attempt = random_id("attempt")
    source = "// no terminal record\n"
    surface = port(
        SimpleNamespace(find_cell_snapshot=lambda _: None),
        _code_mode_read_outcome=AsyncMock(return_value=(attempt, None, None)),
        _code_mode_read_source=AsyncMock(return_value=source),
    )
    value = asyncio.run(surface._invoke_code_mode_control(
        "query_cells", {"target": target}, SimpleNamespace(session_id=session),
    )).public_value()
    assert value == {
        "target": target,
        "meta": {"status": "SUCCESS", "cell_status": "unknown"},
        "content": [{"type": "text", "value": source}],
    }
    surface._code_mode_read_outcome.assert_awaited_once_with(
        session_id=session, cell_id=target["cell_id"],
    )
    surface._code_mode_read_source.assert_awaited_once_with(
        session_id=session, attempt_id=attempt,
    )


def test_manage_cell_reports_actual_terminal_state_and_unsettled_effect_count():
    target = {"kind": "CELL", "cell_id": random_id("cell")}
    capture = SimpleNamespace(error=None)
    owner = SimpleNamespace(
        find_cell_snapshot=lambda _: capture,
        capture_cell=lambda _: capture,
        stop=AsyncMock(return_value={"state": "terminated", "pending_calls": 2}),
        wait_state=AsyncMock(
            return_value={
                "state": "failed",
                "pending_calls": 1,
                "error": {"message": "actual failure"},
            }
        ),
    )
    surface = port(owner)
    result = asyncio.run(
        surface._invoke_code_mode_control(
            "manage_cell", {"target": target, "action": "stop"}, None
        )
    ).public_value()
    assert result["meta"] == {
        "status": "SUCCESS",
        "cell_status": "terminated",
        "pending_calls": 2,
    }
    assert result["target"] == target
    owner.stop.assert_awaited_once_with(target["cell_id"])
    owner.wait_state.assert_not_awaited()
    result = asyncio.run(
        surface._invoke_code_mode_control(
            "manage_cell",
            {"target": target, "action": "wait", "yield_time_ms": 0},
            None,
        )
    ).public_value()
    assert result["meta"] == {
        "status": "SUCCESS",
        "cell_status": "failed",
        "pending_calls": 1,
    }
    assert result["content"] == [{"type": "text", "value": "actual failure"}]
    owner.wait_state.assert_awaited_once_with(target["cell_id"], 0)
    owner.stop.return_value = {"state": "completed", "pending_calls": 0}
    result = asyncio.run(
        surface._invoke_code_mode_control(
            "manage_cell", {"target": target, "action": "stop"}, None
        )
    ).public_value()
    assert result["target"] == target
    assert result["meta"] == {
        "status": "SUCCESS",
        "cell_status": "completed",
        "pending_calls": 0,
    }
    assert owner.stop.await_count == 2
    owner.stop.assert_awaited_with(target["cell_id"])


@pytest.mark.parametrize("expected_state", ["SUCCESS", "APPLICATION_ERROR"])
def test_manage_cell_duration_includes_wait(monkeypatch, expected_state):
    now = 10.0

    def clock():
        return now

    monkeypatch.setattr(tool_runtime, "monotonic", clock)
    monkeypatch.setattr(tool_runtime_results, "monotonic", clock)
    target = {"kind": "CELL", "cell_id": random_id("cell")}

    async def wait_state(cell_id, yield_time_ms):
        nonlocal now
        assert (cell_id, yield_time_ms) == (target["cell_id"], 1_000)
        now += 0.125
        if expected_state == "APPLICATION_ERROR":
            raise CodeModeError("unavailable", "wait failed")
        return {"state": "completed", "pending_calls": 0}

    capture = SimpleNamespace(error=None)
    owner = SimpleNamespace(
        find_cell_snapshot=lambda _: capture,
        capture_cell=lambda _: capture,
        wait_state=wait_state,
    )
    binding = SimpleNamespace(
        tool_name="manage_cell",
        execution_policy=BuiltinExecutionPolicyRef("manage_cell", "fixture"),
    )
    scope = ModelInputScopeKind.ROOT
    borrow = SimpleNamespace(
        code_cell_id=None,
        prepared=SimpleNamespace(access=SimpleNamespace(conversation_scope_kind=scope)),
        execution_binding=lambda _: binding,
    )
    request = {
        "tool_call_id": random_id("call"),
        "attempt_id": random_id("attempt"),
        "turn_id": random_id("turn"),
        "assistant_entry_id": random_id("entry"),
    }
    context = SimpleNamespace(
        **request,
        session_id=random_id("session"),
        attempt_permission_snapshot_fingerprint="permission",
        permission_snapshot_fingerprint="permission",
        conversation_scope_kind=scope.value,
        surface_borrow=borrow,
        cell_cancel_event=None,
    )
    surface = port(
        owner,
        _closed=False,
        _session_id=context.session_id,
        _validate_surface_borrow=lambda *_: None,
    )
    result = asyncio.run(surface.invoke(
        tool_name="manage_cell",
        arguments={"target": target, "action": "wait", "yield_time_ms": 1_000},
        invocation_context=context,
        **request,
    ))
    assert result.state == expected_state
    assert result.physical_observation is not None
    assert result.physical_observation.elapsed_microseconds == 125_000
