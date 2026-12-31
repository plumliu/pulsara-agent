"""Database, provider and execution boundaries of the conversation kernel."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
from typing import get_args, get_type_hints

import pytest

from pulsara_agent.conversation_kernel.limits import (
    STAGE2_LIMITS,
)
from pulsara_agent.conversation_kernel.vocabulary import (
    APPEND_GUARDS,
)
from pulsara_agent.storage.migrations.manifest import (
    CONVERSATION_KERNEL_RELATIONS,
    POSTGRES_RUNTIME_RELATION_PRIVILEGES,
)
from pulsara_agent.storage.migrations.grants import (
    build_postgres_runtime_grant_policy,
)
from pulsara_agent.storage.migrations.manifest import build_postgres_schema_manifest
from pulsara_agent.ports.live_agent_event import LivePayload, ProviderStreamPayload
from pulsara_agent.terminal_protocol.generated_v3 import terminal_kernel_v3_pb2 as wire
from tests.test_stage3_5_architecture import _imports


ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "src/pulsara_agent/conversation_kernel"
PROVIDER_PRODUCTION_MODULES = (
    KERNEL / "assembler.py",
    KERNEL / "runner.py",
    KERNEL / "direct_model.py",
    ROOT / "src/pulsara_agent/llm/normalized_transport.py",
    ROOT / "src/pulsara_agent/llm/adapters/openai/events.py",
    ROOT / "src/pulsara_agent/llm/adapters/openai/responses.py",
    ROOT / "src/pulsara_agent/llm/adapters/openai/chat_completions.py",
    ROOT / "src/pulsara_agent/ports/provider_stream.py",
    ROOT / "src/pulsara_agent/ports/live_agent_event.py",
)


def test_stage2_schema_runtime_grants_and_append_guard_have_single_owners() -> None:
    assert APPEND_GUARDS == ("HostWriterGuard",)

    policy = build_postgres_runtime_grant_policy()
    assert policy.relation_privileges == POSTGRES_RUNTIME_RELATION_PRIVILEGES
    assert build_postgres_schema_manifest().product_relations == (
        CONVERSATION_KERNEL_RELATIONS
    )


def test_stage2_provider_production_graph_has_one_live_vocabulary() -> None:
    forbidden_modules = {
        "pulsara_agent.llm.raw_provider",
        "pulsara_agent.llm.drafts",
        "pulsara_agent.llm.sanitizing_transport",
    }
    for path in PROVIDER_PRODUCTION_MODULES:
        assert forbidden_modules.isdisjoint(_imports(path)), path
    assert set(get_args(ProviderStreamPayload)) < set(get_args(LivePayload))


def test_stage2_production_imports_do_not_initialize_legacy_authority_graphs() -> None:
    """Catch eager package facades that defeat a clean direct-import AST."""

    script = """
import json
import sys
import pulsara_agent.conversation_kernel.host
import pulsara_agent.terminal_protocol.v3_gateway

forbidden = (
    "pulsara_agent.event",
    "pulsara_agent.event_log",
    "pulsara_agent.graph.oxigraph",
    "pulsara_agent.llm.drafts",
    "pulsara_agent.llm.raw_provider",
    "pulsara_agent.llm.sanitizing_transport",
    "pulsara_agent.runtime.session",
    "pulsara_agent.runtime.terminal_presentation",
    "pulsara_agent.terminal_protocol.gateway",
)
observed = sorted(
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)
)
print(json.dumps(observed))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert json.loads(completed.stdout) == []


@pytest.mark.postgres
def test_stage2_runtime_relation_privileges_match_the_installed_schema(
    stage2_migrated_postgres_database,
):
    import psycopg

    with psycopg.connect(stage2_migrated_postgres_database.runtime_dsn) as connection:
        privileges = connection.execute(
            """
            SELECT c.relname, ARRAY(
                SELECT p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE',
                                           'TRUNCATE','REFERENCES','TRIGGER']) AS p
                WHERE has_table_privilege(c.oid, p)
            )
            FROM pg_class c
            WHERE c.relnamespace='pulsara_v3'::regnamespace AND c.relkind='r'
            """
        ).fetchall()
    assert {name: tuple(grants) for name, grants in privileges} == POSTGRES_RUNTIME_RELATION_PRIVILEGES


def test_stage2_product_limits_are_positive() -> None:
    assert all(value > 0 for value in asdict(STAGE2_LIMITS).values())


def test_stage2_protocol_v3_does_not_expose_durable_event_or_blob_identity() -> None:
    descriptor = wire.DESCRIPTOR
    assert descriptor.package == "pulsara.terminal.v3"
    assert not descriptor.GetOptions().HasField("go_package")
    messages = list(descriptor.message_types_by_name.values())
    while messages:
        message = messages.pop()
        assert message.name not in {"StoredCommittedEvent", "RawStoredEvent"}
        assert {"blob_id", "private_url"}.isdisjoint(message.fields_by_name), message.full_name
        messages.extend(message.nested_types)


@pytest.mark.postgres
def test_repository_tap_sees_only_committed_events_once(
    stage2_migrated_postgres_database, monkeypatch,
):
    from pulsara_agent.conversation_kernel.repository import ConversationKernelRepository
    from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
    from tests.support.postgres import verified_postgres_provider
    from tests.test_conversation_fork import new_session, rows, turn
    from tests.test_turn_interruption_history import stop

    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    observed = []

    def tap(events):
        # An independent read must already see the event during the callback.
        for event in events:
            visible = rows(repository, "SELECT event_id FROM pulsara_v3.agent_events WHERE event_id=%s",
                           (event.event_id,))
            observed.append((event, visible))

    repository = ConversationKernelRepository(provider, post_commit_tap=tap)
    guard = new_session(repository).guard
    turn_id, _, _ = turn(repository, guard, "observe commit order", finish=False)
    observed.clear()
    connect = provider.connection
    failure = OSError("rollback before commit")

    @contextmanager
    def fail_commit(**kwargs):
        with connect(**kwargs) as connection:
            yield connection
            if kwargs["lane"] is PostgresConnectionLane.HOST_CONTROL:
                raise failure

    with monkeypatch.context() as patch:
        patch.setattr(provider, "connection", fail_commit)
        with pytest.raises(OSError) as caught:
            stop(repository, guard, turn_id)
    assert caught.value is failure and not observed
    assert stop(repository, guard, turn_id)
    assert not stop(repository, guard, turn_id)
    [(event, visible)] = observed
    assert event.turn_id == turn_id
    assert visible == [{"event_id": event.event_id}]


def test_stage2_planning_and_invocation_have_separate_ports() -> None:
    from pulsara_agent.conversation_kernel.compaction.coordinator import CompactionCoordinator
    from pulsara_agent.conversation_kernel.provider_dispatch import ProviderDispatchCoordinator
    from pulsara_agent.conversation_kernel.runner import ConversationKernelRunner
    from pulsara_agent.conversation_kernel.tool_contracts import ToolInvocationPort, ToolSurfacePlanningPort
    from pulsara_agent.conversation_kernel.tool_execution import ToolBatchExecutor

    composition = get_type_hints(ConversationKernelRunner.__init__)["tools"]
    assert {ToolSurfacePlanningPort, ToolInvocationPort} <= set(composition.__mro__)
    for owner in (ProviderDispatchCoordinator, CompactionCoordinator):
        assert get_type_hints(owner.__init__)["tools"] is ToolSurfacePlanningPort
    assert get_type_hints(ToolBatchExecutor.__init__)["tools"] is ToolInvocationPort


def test_stage2_kernel_dependency_direction() -> None:
    for relative in (
        "provider_dispatch.py", "tool_execution.py", "turn_admission.py",
        "steer_consumption.py", "plan_runtime.py", "memory/dispatch.py",
        "compaction/coordinator.py",
    ):
        assert "pulsara_agent.conversation_kernel.runner" not in _imports(KERNEL / relative), relative

    forbidden = {
        "extensions.py": ("pulsara_agent.conversation_kernel.repository",),
        "tool_execution.py": (
            "pulsara_agent.conversation_kernel.provider_dispatch",
            "pulsara_agent.model_input.compiler",
            "pulsara_agent.conversation_kernel.host",
        ),
        "compaction/coordinator.py": (
            "pulsara_agent.conversation_kernel.host",
            "pulsara_agent.conversation_kernel.subagent",
            "pulsara_agent.llm.adapters",
        ),
        "tool_contracts.py": (
            "pulsara_agent.conversation_kernel.repository",
            "pulsara_agent.conversation_kernel.host",
            "pulsara_agent.conversation_kernel.runner",
            "pulsara_agent.conversation_kernel.tool_runtime",
            "pulsara_agent.llm.adapters",
        ),
    }
    for relative, roots in forbidden.items():
        for dependency in _imports(KERNEL / relative):
            assert not any(dependency == root or dependency.startswith(root + ".")
                           for root in roots), (relative, dependency)
