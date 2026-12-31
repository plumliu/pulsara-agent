from __future__ import annotations
from tests.support.model_config import scheduled_task_service

import asyncio
from dataclasses import fields
from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError

from pulsara_agent.capability.builtin_catalog import builtin_tool_catalog_entry
from pulsara_agent.conversation_kernel.live import LiveAgentEventBus, LIVE_PAYLOAD_TYPE_BY_EVENT
from pulsara_agent.conversation_kernel.tool_policy import (
    DefaultToolDispatchAuthorizationPolicy,
)
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.conversation_kernel.tool_contracts import (
    ProcessLocalEffectSettlementToken,
)
from pulsara_agent.conversation_kernel.vocabulary import (
    APPEND_GUARDS,
    COMMITTED_EVENT_DESCRIPTORS,
    LIVE_EVENT_TYPES,
    SUBJECT_SLOTS,
    AppendGuardKind,
    CommittedEventType,
    LiveEventType,
    SubjectSlot,
)
from pulsara_agent.ports.live_agent_event import TerminalProcessCompletedPayload
from pulsara_agent.ports.terminal import (
    _inline_schema_references,
    parse_exec_process_input,
    parse_manage_process_input,
    exec_process_input_schema,
)
from pulsara_agent.ports.terminal_observation import (
    CellOutputContent,
)
from pulsara_agent.storage.migrations.manifest import CONVERSATION_KERNEL_RELATIONS
from tests.test_stage3_5_architecture import _imports
from pulsara_agent.terminal_process.output import (
    TERMINAL_HOST_OUTPUT_MEMORY_BYTES,
    TERMINAL_OUTPUT_MEMORY_BYTES,
)


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "pulsara_agent"


def test_terminal_schema_titles_are_removed_only_at_schema_nodes():
    schema = {
        "type": "object",
        "title": "Container",
        "properties": {
            "title": {"type": "string", "title": "Title field"},
            "description": {"type": "string", "title": "Description field"},
            "config": {"$ref": "#/$defs/Config"},
        },
        "$defs": {
            "Config": {
                "type": "object",
                "title": "Config",
                "default": {"title": "Keep data", "description": "Keep data"},
                "properties": {"title": {"type": "string", "title": "Nested title"}},
            }
        },
    }
    result = _inline_schema_references(schema)
    assert "title" not in result
    assert result["properties"]["title"] == {"type": "string"}
    assert result["properties"]["description"] == {"type": "string"}
    config = result["properties"]["config"]
    assert "title" not in config
    assert config["properties"]["title"] == {"type": "string"}
    assert config["default"] == {"title": "Keep data", "description": "Keep data"}
    assert schema["title"] == "Container"


def test_round2_closed_oracles_and_no_durable_terminal_authority(
    tmp_path: Path,
) -> None:
    assert len(COMMITTED_EVENT_DESCRIPTORS) == 24
    assert len(LIVE_EVENT_TYPES) == 20
    assert len(SUBJECT_SLOTS) == 8
    assert len(APPEND_GUARDS) == 1
    assert len(CONVERSATION_KERNEL_RELATIONS) == 29
    terminal_names = {
        "exec_process",
        "manage_process",
        "query_processes",
    }
    tool_owner = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
        workspace_root=tmp_path,
        host_owner_id='host:67u6fcd4rvw72ska4wdziwus4a',
        authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        session_id='session:ugdptgf7up3cikmvqamyfkq22a',
        live_bus=LiveAgentEventBus(),
    )
    try:
        execution_bindings = {
            item.tool_name: item for item in tool_owner.executor_bindings
        }
        assert terminal_names <= set(execution_bindings)
        for name in terminal_names:
            binding = execution_bindings[name]
            assert binding.catalog_entry is builtin_tool_catalog_entry(name)
            assert binding.executor_identity
    finally:
        asyncio.run(tool_owner.aclose())
    assert set(CONVERSATION_KERNEL_RELATIONS).isdisjoint({
        "terminal_processes", "terminal_outputs", "terminal_monitors",
        "terminal_notifications", "terminal_delivery_receipts",
    })
    assert set(LIVE_PAYLOAD_TYPE_BY_EVENT) == set(LiveEventType)
    assert LIVE_PAYLOAD_TYPE_BY_EVENT[LiveEventType.TERMINAL_PROCESS_COMPLETED] is TerminalProcessCompletedPayload
    assert set(CommittedEventType).isdisjoint(LiveEventType)


def test_round2_terminal_observation_descriptor_and_payload_surface_are_narrow() -> (
    None
):
    descriptor = next(
        item
        for item in COMMITTED_EVENT_DESCRIPTORS
        if item.event_type is CommittedEventType.TERMINAL_OBSERVATION_ACCEPTED
    )
    assert descriptor.subject_slot is SubjectSlot.ENTRY
    assert descriptor.append_guards == (AppendGuardKind.HOST_WRITER,)
    assert CellOutputContent.__dataclass_params__.frozen is True
    assert [item.name for item in fields(ProcessLocalEffectSettlementToken)] == [
        "token_id",
        "prepared",
    ]
    prepared_field = fields(ProcessLocalEffectSettlementToken)[1]
    assert prepared_field.repr is False
    assert prepared_field.compare is False


def test_round2_physical_owners_do_not_import_semantic_authority() -> None:
    forbidden = (
        "pulsara_agent.conversation_kernel.repository",
        "pulsara_agent.terminal_protocol",
        "pulsara_agent.storage.migrations",
    )
    for module in ("output.py", "manager.py"):
        for dependency in _imports(SRC / "terminal_process" / module):
            assert not any(dependency == root or dependency.startswith(root + ".")
                           for root in forbidden), (module, dependency)


@pytest.mark.postgres
def test_terminal_cursors_are_process_local_and_turns_reference_the_initial_entry(
    stage2_migrated_postgres_database,
) -> None:
    with psycopg.connect(stage2_migrated_postgres_database.runtime_dsn) as connection:
        columns = connection.execute(
            """
            SELECT table_name, column_name, is_nullable
            FROM information_schema.columns WHERE table_schema='pulsara_v3'
            """
        ).fetchall()
        assert {"terminal_cursor", "retained_from_cursor", "through_cursor"}.isdisjoint(
            column for _, column, _ in columns
        )
        turns = {column: nullable for table, column, nullable in columns if table == "turns"}
        assert turns["initial_entry_id"] == "NO"
        assert "initial_entry_kind" not in turns
        assert connection.execute(
            """
            SELECT k.condeferrable, k.condeferred FROM pg_constraint k
            JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=ANY(k.conkey)
            WHERE k.conrelid='pulsara_v3.turns'::regclass AND k.contype='f'
              AND k.confrelid='pulsara_v3.transcript_entries'::regclass
              AND a.attname='initial_entry_id'
            """
        ).fetchall() == [(True, True)]


def test_round2_strict_three_tool_input_contracts_fail_closed() -> None:
    assert "terminal_session_id" not in exec_process_input_schema()["properties"]
    assert parse_exec_process_input({"command": "true"}).yield_time_ms == 10_000
    with pytest.raises(ValidationError):
        parse_exec_process_input({"command": "true", "yield_time_ms": "1"})
    with pytest.raises(ValidationError):
        parse_exec_process_input({"command": "true", "unexpected": True})
    with pytest.raises(ValidationError):
        parse_manage_process_input(
            {"action": "wait", "target": {"kind": "PROCESS", "process_id": "p"}, "timeout_seconds": "1"}
        )


def test_terminal_spool_memory_thresholds_are_explicit() -> None:
    assert TERMINAL_OUTPUT_MEMORY_BYTES == 16 * 1024 * 1024
    assert TERMINAL_HOST_OUTPUT_MEMORY_BYTES == 128 * 1024 * 1024
