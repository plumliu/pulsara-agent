"""Delegation keeps identity, lifecycle and content in the shared session queue."""

from datetime import datetime, timezone
from dataclasses import replace
from time import monotonic

import pytest
from psycopg.rows import dict_row

from pulsara_agent.identity import random_id, derive_id
from pulsara_agent.conversation_kernel.blob import CanonicalContentPublisher
from pulsara_agent.conversation_kernel.repository_errors import (
    ConversationKernelConflict,
)
from pulsara_agent.conversation_kernel.contracts import InlineContent, SessionLifecycle
from pulsara_agent.conversation_kernel.content_parts import read_content_parts
from pulsara_agent.conversation_kernel.repository import (
    ConversationKernelRepository,
    AssistantTextBlock,
    AssistantToolCallBlock,
)
from pulsara_agent.conversation_kernel.subagents.collaboration_contracts import (
    PreparedAgentRequest,
    prepare_batch_refs,
)
from pulsara_agent.llm.input import FrozenPromptContent
from pulsara_agent.primitives.context import freeze_json
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from tests.support.model_config import (
    start_test_root_turn,
    test_model_binding,
    test_model_runtime,
)
from tests.support.postgres import verified_postgres_provider

pytestmark = pytest.mark.postgres


def deadline():
    return monotonic() + 30


def now():
    return datetime.now(timezone.utc)


@pytest.fixture
def source(stage2_migrated_postgres_database):
    repository = ConversationKernelRepository(
        verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    )
    lease = repository.acquire_host_writer(
        intent="NEW",
        session_id=random_id("session"),
        workspace_id=random_id("workspace"),
        writer_owner_id=random_id("host"),
        lease_seconds=300,
        deadline_monotonic=deadline(),
    )
    binding = test_model_binding(test_model_runtime())
    turn_id = random_id("turn")
    start_test_root_turn(
        repository,
        lease.guard,
        command_id=random_id("command"),
        turn_id=turn_id,
        entry_id=random_id("entry"),
        context_binding_revision_id=random_id("binding"),
        permission_snapshot_id=random_id("permission"),
        requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
        model_call_binding=binding,
        content=FrozenPromptContent.text("Delegate independent investigations."),
        occurred_at=now(),
        deadline_monotonic=deadline(),
    )
    cut = repository.prepare_provider_input_cut(
        lease.guard, turn_id=turn_id, deadline_monotonic=deadline()
    )
    entry_id, call_id, attempt_id = (
        random_id("entry"),
        random_id("call"),
        random_id("attempt"),
    )
    repository.commit_assistant_message(
        lease.guard,
        cut=cut,
        entry_id=entry_id,
        blocks=(
            AssistantToolCallBlock(
                random_id("block"),
                call_id,
                "exec_cell",
                freeze_json(
                    {"code": 'await tools.run_agent([{instruction:"Investigate."}]);'}
                ),
            ),
        ),
        occurred_at=now(),
        actor_id="test-model",
        deadline_monotonic=deadline(),
    )
    with repository._writer_transaction(
        lease.guard, deadline_monotonic=deadline()
    ) as c:
        permission = repository._permission_from_row(
            c.execute(
                "SELECT * FROM pulsara_v3.turns WHERE id=%s", (turn_id,)
            ).fetchone()
        )
    repository.accept_tool_attempt(
        lease.guard,
        attempt_id=attempt_id,
        assistant_entry_id=entry_id,
        tool_call_id=call_id,
        authorization_kind="BYPASS",
        authorization_reference="test",
        actor_kind="runtime",
        actor_id="test",
        remote_idempotency_key=None,
        retry_of_attempt_id=None,
        permission_snapshot_fingerprint=permission.snapshot_fingerprint,
        occurred_at=now(),
        deadline_monotonic=deadline(),
    )
    repository.freeze_code_mode_source(
        lease.guard,
        attempt_id=attempt_id,
        content=InlineContent.from_bytes(
            b'await tools.run_agent([{instruction:"Investigate."}]);',
            media_type="text/javascript",
        ),
        deadline_monotonic=deadline(),
    )
    from pulsara_agent.conversation_kernel.tool_invocations import (
        ToolInvocationSource,
        ToolInvocationSourceKind,
        current_tool_invocation,
    )

    code_call_id, code_attempt_id = random_id("call"), random_id("attempt")
    refs = prepare_batch_refs([{}])
    source = ToolInvocationSource(
        code_call_id,
        ToolInvocationSourceKind.CODE_MODE_CALL,
        turn_id,
        source_exec_attempt_id=attempt_id,
        call_sequence=1,
        tool_name="run_agent",
        original_arguments=freeze_json(
            {
                "members": [
                    {
                        "agent_id": refs["agents"][0]["agent_id"],
                        "work_id": refs["works"][0]["work_id"],
                        "parameters": {"instruction": "Investigate."},
                    }
                ]
            }
        ),
    )
    token = current_tool_invocation.set(source)
    try:
        repository.accept_tool_attempt(
            lease.guard,
            attempt_id=code_attempt_id,
            assistant_entry_id=None,
            tool_call_id=code_call_id,
            authorization_kind="BYPASS",
            authorization_reference="test",
            actor_kind="runtime",
            actor_id="test",
            remote_idempotency_key=None,
            retry_of_attempt_id=None,
            permission_snapshot_fingerprint=permission.snapshot_fingerprint,
            occurred_at=now(),
            deadline_monotonic=deadline(),
        )
    finally:
        current_tool_invocation.reset(token)

    def admit(*requests):
        return repository.admit_agent_requests(
            lease.guard,
            requests=requests,
            source_turn_id=turn_id,
            source_tool_attempt_id=code_attempt_id,
            model_call_binding=binding,
            permission_snapshot=permission,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )

    return repository, lease, admit


def request(*, agent_id=None, work_id=None, create=True, **kwargs):
    return PreparedAgentRequest(
        agent_id=agent_id or random_id("session"),
        work_id=work_id or random_id("queue"),
        instruction=kwargs.pop("instruction", "Investigate."),
        create_agent=create,
        **kwargs,
    )


def test_session_list_counts_subagent_sessions_once_when_work_is_reused(source):
    from pulsara_agent.conversation_kernel.host import (
        _list_resumable_session_rows_across_workspaces,
    )

    repository, root, admit = source
    first, second = request(), request()
    admit(first, second)
    admit(request(agent_id=first.agent_id, create=False))
    rows = _list_resumable_session_rows_across_workspaces(
        repository, "u_local", SessionLifecycle.OPEN, deadline()
    )
    summary = next(row for row in rows if row["id"] == root.guard.session_id)
    assert summary["subagent_count"] == 2
    assert all(row["id"] not in {first.agent_id, second.agent_id} for row in rows)


def start(repository, req):
    lease = repository.acquire_host_writer(
        intent="EXISTING",
        session_id=req.agent_id,
        workspace_id=repository.read_agent_runtime_state(
            session_id=req.agent_id, deadline_monotonic=deadline()
        )["workspace_id"],
        writer_owner_id=random_id("host"),
        lease_seconds=300,
        deadline_monotonic=deadline(),
    )
    candidate = repository.prepare_prompt_head_consumption(
        session_id=req.agent_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    assert candidate is not None
    result = repository.consume_prepared_prompt_head(
        lease.guard,
        candidate=candidate,
        deadline_monotonic=deadline(),
    )
    assert result.kind.value == "FULL"
    assert (
        repository.confirm_prepared_prompt_head_consumption(
            candidate=candidate, deadline_monotonic=deadline()
        ).kind.value
        == "FULL"
    )
    return lease, candidate


def finish(repository, lease, candidate, text):
    cut = repository.prepare_provider_input_cut(
        lease.guard, turn_id=candidate.exact_turn_id, deadline_monotonic=deadline()
    )
    content = CanonicalContentPublisher(repository.connection_provider).materialize(
        session_id=lease.guard.session_id,
        content=text.encode(),
        media_type="text/plain",
        codec="utf-8",
        deadline_monotonic=deadline(),
    )
    repository.commit_assistant_message(
        lease.guard,
        cut=cut,
        entry_id=random_id("entry"),
        blocks=(AssistantTextBlock(random_id("block"), content),),
        complete_turn=True,
        occurred_at=now(),
        actor_id="test-model",
        deadline_monotonic=deadline(),
    )


def test_batch_failure_has_no_partial_sessions_and_combined_fifo_cycle_is_rejected(
    source,
):
    repository, root, admit = source
    good = request()
    bad = request(materials=(random_id("queue"),))
    with pytest.raises(Exception):
        admit(good, bad)
    assert (
        repository.read_agent_runtime_state(
            session_id=good.agent_id, deadline_monotonic=deadline()
        )
        is None
    )
    later = random_id("queue")
    first = request(depends_on=(later,))
    second = request(agent_id=first.agent_id, work_id=later, create=False)
    with pytest.raises(ValueError, match="waiting cycle"):
        admit(first, second)
    assert (
        repository.list_root_agent_session_ids(
            root_session_id=root.guard.session_id, deadline_monotonic=deadline()
        )
        == ()
    )


def test_cancel_cascades_without_empty_turn_and_preserves_independent_fifo_work(source):
    repository, root, admit = source
    a = request()
    b = request(depends_on=(a.work_id,))
    c = request(depends_on=(b.work_id,))
    independent = request(agent_id=b.agent_id, create=False)
    admit(a, b, c, independent)
    assert (
        repository.prepare_prompt_head_consumption(
            session_id=b.agent_id,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )
        is None
    )
    repository.cancel_agent_requests(
        root.guard,
        agent_id=a.agent_id,
        work_id=a.work_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    for req in (a, b, c):
        work = repository.query_agent_work(
            root_session_id=root.guard.session_id,
            work_id=req.work_id,
            deadline_monotonic=deadline(),
        )
        assert work["status"] == "stopped" and work["turn_id"] is None
    assert repository.read_agent_runtime_state(
        session_id=b.agent_id, deadline_monotonic=deadline()
    )["head_ready"]
    lease, candidate = start(repository, independent)
    assert candidate.queue_item_id == independent.work_id


def test_full_results_are_owned_and_ordered_before_first_model_input(source):
    repository, root, admit = source
    a = request()
    b = request()
    receiver = request(
        depends_on=(a.work_id, b.work_id),
        instruction="Compare both results.",
        initial_context=("Selected ROOT history.",),
    )
    admit(a, b, receiver)
    # Complete in the opposite order to the dependency declaration.
    lb, cb = start(repository, b)
    finish(repository, lb, cb, "second-result")
    repository.resolve_agent_dependencies(
        session_id=receiver.agent_id, deadline_monotonic=deadline()
    )
    la, ca = start(repository, a)
    large = "first-result:" + ("x" * 100_000)
    finish(repository, la, ca, large)
    repository.resolve_agent_dependencies(
        session_id=receiver.agent_id, deadline_monotonic=deadline()
    )
    assert (
        repository.query_agent_work(
            root_session_id=root.guard.session_id,
            work_id=a.work_id,
            deadline_monotonic=deadline(),
        )["final"]
        == large
    )
    repository.release_host_writer(la.guard, deadline_monotonic=deadline())
    assert (
        repository.delete_session(
            session_id=a.agent_id,
            memory_domain_id="u_local",
            closed_writer=la.guard,
            deadline_monotonic=deadline(),
            required_lifecycle=None,
        )
        == "DELETED"
    )
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        queued_parts = read_content_parts(connection, queue_item_id=receiver.work_id)
    assert [part.value for part in queued_parts] == [
        "Compare both results.",
        "Selected ROOT history.",
        large,
        "second-result",
    ]
    lr, candidate = start(repository, receiver)
    entries = candidate.ordered_input_entries
    texts = ["".join(p.text for p in e.canonical_prompt.content.parts) for e in entries]
    assert texts == [
        "Compare both results.",
        "Selected ROOT history.",
        large,
        "second-result",
    ]
    assert entries[0].entry_id == candidate.exact_initial_entry_id
    confirmation = repository.confirm_prepared_prompt_head_consumption(
        candidate=candidate, deadline_monotonic=deadline()
    )
    group = confirmation.accepted.started_input_group
    assert group.ordered_items[0].source_entry_sequence == 1
    assert group.provider_input_through_sequence == 4
    assert group.predecessor_through_sequence == 0
    assert group.initial_source_through_sequence == 0
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as c:
        rows = c.execute(
            "SELECT input_origin,id FROM pulsara_v3.transcript_entries WHERE session_id=%s ORDER BY entry_sequence",
            (receiver.agent_id,),
        ).fetchall()
        assert [r["input_origin"] for r in rows] == [
            "AGENT_INSTRUCTION",
            "AGENT_MATERIAL",
            "AGENT_MATERIAL",
            "AGENT_MATERIAL",
        ]
        assert read_content_parts(c, queue_item_id=receiver.work_id) == ()
        accepted_parts = tuple(
            part for row in rows for part in read_content_parts(c, entry_id=row["id"])
        )
        assert accepted_parts == queued_parts
        turn = c.execute(
            "SELECT initial_entry_id FROM pulsara_v3.turns WHERE id=%s",
            (candidate.exact_turn_id,),
        ).fetchone()
        queue = c.execute(
            "SELECT consumed_entry_id FROM pulsara_v3.prompt_queue_items WHERE id=%s",
            (receiver.work_id,),
        ).fetchone()
        assert (
            turn["initial_entry_id"]
            == queue["consumed_entry_id"]
            == entries[0].entry_id
        )
    assert (
        repository.query_agent_work(
            root_session_id=root.guard.session_id,
            work_id=receiver.work_id,
            deadline_monotonic=deadline(),
        )["status"]
        == "running"
    )
    facts = repository.read_agent_work_graph_facts(
        root_session_id=root.guard.session_id,
        work_id=receiver.work_id,
        deadline_monotonic=deadline(),
    )
    assert facts["status"] == "running"
    assert facts["consumed_entry_id"] == candidate.exact_initial_entry_id
    assert facts["turn_id"] == candidate.exact_turn_id
    assert facts["inputs"] == (
        {"kind": "dependency", "source_work_id": a.work_id, "ordinal": 0},
        {"kind": "dependency", "source_work_id": b.work_id, "ordinal": 1},
    )
    assert (
        repository.read_agent_work_graph_facts(
            root_session_id=root.guard.session_id,
            work_id=a.work_id,
            deadline_monotonic=deadline(),
        )
        is None
    )


def test_work_input_identities_are_confirmed_and_graph_does_not_hydrate(
    source, monkeypatch
):
    repository, root, admit = source
    first, second = request(), request()
    admit(first, second)
    lease, candidate = start(repository, second)
    finish(repository, lease, candidate, "material body")
    receiver = request(
        depends_on=(first.work_id,), materials=(first.work_id, second.work_id)
    )
    admit(receiver)
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        turn = connection.execute(
            "SELECT * FROM pulsara_v3.turns WHERE session_id=%s AND status='RUNNING'",
            (root.guard.session_id,),
        ).fetchone()
        attempts = connection.execute(
            """SELECT a.id, i.source_exec_attempt_id
               FROM pulsara_v3.tool_execution_attempts a
               JOIN pulsara_v3.tool_invocations i ON i.session_id=a.session_id AND i.id=a.invocation_id
               WHERE a.session_id=%s AND i.source_kind='CODE_MODE_CALL' AND i.tool_name='run_agent'""",
            (root.guard.session_id,),
        ).fetchall()
        assert len(attempts) == 1
        attempt = attempts[0]
        permission = repository._permission_from_row(turn)
    from pulsara_agent.llm.model_connections import model_call_binding_from_dict

    confirmation = dict(
        source_turn_id=turn["id"],
        source_tool_attempt_id=attempt["id"],
        model_call_binding=model_call_binding_from_dict(turn["model_call_binding"]),
        permission_snapshot=permission,
        deadline_monotonic=deadline(),
    )
    assert (
        repository.confirm_agent_requests(
            root.guard, requests=(receiver,), **confirmation
        )[0]["work_id"]
        == receiver.work_id
    )
    with pytest.raises(Exception, match="differs from its prepared"):
        repository.confirm_agent_requests(
            root.guard,
            requests=(receiver,),
            **{
                **confirmation,
                "source_tool_attempt_id": attempt["source_exec_attempt_id"],
            },
        )
    with pytest.raises(Exception, match="differs from its prepared"):
        repository.confirm_agent_requests(
            root.guard,
            requests=(replace(receiver, depends_on=(second.work_id,)),),
            **confirmation,
        )
    monkeypatch.setattr(
        repository,
        "_agent_prompt_text",
        lambda *args: pytest.fail("graph hydrated a prompt"),
    )
    facts = repository.read_agent_work_graph_facts(
        root_session_id=root.guard.session_id,
        work_id=receiver.work_id,
        deadline_monotonic=deadline(),
    )
    assert facts["consumed_entry_id"] is None and facts["turn_id"] is None
    assert facts["inputs"] == (
        {"kind": "dependency", "source_work_id": first.work_id, "ordinal": 0},
        {"kind": "material", "source_work_id": second.work_id, "ordinal": 1},
    )
    assert (
        repository.read_agent_work_graph_facts(
            root_session_id=random_id("session"),
            work_id=receiver.work_id,
            deadline_monotonic=deadline(),
        )
        is None
    )


@pytest.mark.parametrize("kind", ["dependency", "material"])
@pytest.mark.parametrize("body", ["", "  "])
def test_empty_work_material_is_stored_and_projected_once(source, kind, body):
    repository, root, admit = source
    parent = request()
    admit(parent)
    lease, candidate = start(repository, parent)
    finish(repository, lease, candidate, body)
    receiver = request(
        **{"depends_on" if kind == "dependency" else "materials": (parent.work_id,)}
    )
    admit(receiver)
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        inputs = connection.execute(
            "SELECT work_inputs FROM pulsara_v3.prompt_queue_items WHERE id=%s",
            (receiver.work_id,),
        ).fetchone()["work_inputs"]
    assert inputs == [
        dict(kind="instruction", ordinal=0, content_start=0, content_count=1),
        dict(
            kind=kind,
            source_work_id=parent.work_id,
            ordinal=0,
            ready=True,
            content_start=1,
            content_count=0 if body == "" else 1,
        ),
    ]
    _, candidate = start(repository, receiver)
    assert [
        part.text
        for entry in candidate.ordered_input_entries
        for part in entry.canonical_prompt.content.parts
    ] == [
        "Investigate.",
    ] + ([] if body == "" else [body])
    confirmation = repository.confirm_prepared_prompt_head_consumption(
        candidate=candidate, deadline_monotonic=deadline()
    )
    assert confirmation.kind.value == "FULL"


def test_source_deletion_before_dependency_scan_does_not_deadlock(source, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    repository, root, admit = source
    predecessor = request()
    source_work = request(depends_on=(predecessor.work_id,))
    receiver = request(depends_on=(source_work.work_id,))
    admit(predecessor, source_work, receiver)
    found_sources = Event()
    original = repository._work_input_source_sessions

    def observed(connection, **kwargs):
        result = original(connection, **kwargs)
        if source_work.agent_id in result.values():
            found_sources.set()
        return result

    monkeypatch.setattr(repository, "_work_input_source_sessions", observed)
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.HOST_CONTROL,
        deadline_monotonic=deadline(),
    ) as deleting:
        deleting.execute(
            "SELECT id FROM pulsara_v3.sessions WHERE id=%s FOR UPDATE",
            (source_work.agent_id,),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                repository.resolve_agent_dependencies,
                session_id=receiver.agent_id,
                deadline_monotonic=deadline(),
            )
            assert found_sources.wait(5)
            deleting.execute(
                "DELETE FROM pulsara_v3.sessions WHERE id=%s", (source_work.agent_id,)
            )
            deleting.execute("SET CONSTRAINTS ALL IMMEDIATE")
            deleting.commit()
            future.result(timeout=10)
    work = repository.query_agent_work(
        root_session_id=root.guard.session_id,
        work_id=receiver.work_id,
        deadline_monotonic=deadline(),
    )
    assert work["status"] == "stopped"
    assert work["terminal_reason"] == "DEPENDENCY_NOT_SUCCESSFUL:" + source_work.work_id


def test_materialization_wins_against_concurrent_source_deletion(source, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from pulsara_agent.conversation_kernel._repository import (
        deletion as deletion_operations,
    )

    repository, root, admit = source
    previous = request()
    admit(previous)
    lease, candidate = start(repository, previous)
    finish(repository, lease, candidate, "independent snapshot")
    repository.release_host_writer(lease.guard, deadline_monotonic=deadline())
    next_work = request(depends_on=(previous.work_id,))
    reading, continue_read, deleting = Event(), Event(), Event()
    original_read = repository._agent_work_in_connection
    original_lock = deletion_operations.lock_session_admission

    def paused_read(connection, *, root_session_id, work_id):
        if work_id == previous.work_id:
            reading.set()
            assert continue_read.wait(10)
        return original_read(
            connection, root_session_id=root_session_id, work_id=work_id
        )

    def observed_delete_lock(connection, *, session_id):
        original_lock(connection, session_id=session_id)
        if session_id == previous.agent_id:
            deleting.set()

    monkeypatch.setattr(repository, "_agent_work_in_connection", paused_read)
    monkeypatch.setattr(
        deletion_operations, "lock_session_admission", observed_delete_lock
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = pool.submit(admit, next_work)
        assert reading.wait(5)
        retired = pool.submit(
            repository.delete_session,
            session_id=previous.agent_id,
            memory_domain_id="u_local",
            closed_writer=lease.guard,
            required_lifecycle=None,
            deadline_monotonic=deadline(),
        )
        assert deleting.wait(5)
        continue_read.set()
        assert accepted.result(timeout=10)[0]["work_id"] == next_work.work_id
        assert retired.result(timeout=10) == "DELETED"
    _, next_candidate = start(repository, next_work)
    assert (
        next_candidate.ordered_input_entries[-1].canonical_prompt.content.parts[0].text
        == "independent snapshot"
    )
    assert (
        repository.read_agent_work_graph_facts(
            root_session_id=root.guard.session_id,
            work_id=previous.work_id,
            deadline_monotonic=deadline(),
        )
        is None
    )


def test_reused_agent_source_delete_wins_before_admission(source, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from pulsara_agent.conversation_kernel._repository import subagents as operations

    repository, root, admit = source
    previous = request()
    admit(previous)
    lease, candidate = start(repository, previous)
    finish(repository, lease, candidate, "completed")
    repository.release_host_writer(lease.guard, deadline_monotonic=deadline())
    next_work = request(
        agent_id=previous.agent_id, create=False, depends_on=(previous.work_id,)
    )
    target_lock = Event()
    original = operations.lock_session_admission

    def observed(connection, *, session_id):
        original(connection, session_id=session_id)
        if session_id == previous.agent_id:
            target_lock.set()

    monkeypatch.setattr(operations, "lock_session_admission", observed)
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.HOST_CONTROL,
        deadline_monotonic=deadline(),
    ) as deleting:
        deleting.execute(
            "SELECT id FROM pulsara_v3.sessions WHERE id=%s FOR UPDATE",
            (previous.agent_id,),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(admit, next_work)
            assert target_lock.wait(5)
            deleting.execute(
                "DELETE FROM pulsara_v3.sessions WHERE id=%s", (previous.agent_id,)
            )
            deleting.execute("SET CONSTRAINTS ALL IMMEDIATE")
            deleting.commit()
            with pytest.raises(Exception, match="unavailable"):
                future.result(timeout=10)
    assert (
        repository.query_agent_work(
            root_session_id=root.guard.session_id,
            work_id=next_work.work_id,
            deadline_monotonic=deadline(),
        )
        is None
    )


def test_input_lock_replan_rolls_back_before_retrying_admission(source, monkeypatch):
    from pulsara_agent.conversation_kernel._repository.subagents import (
        _WorkInputsReplan,
    )

    repository, _root, admit = source
    work = request()
    checks = []
    original = repository._verify_work_input_source_locks

    def replan_once(connection, **kwargs):
        checks.append(True)
        if len(checks) == 1:
            raise _WorkInputsReplan()
        return original(connection, **kwargs)

    monkeypatch.setattr(repository, "_verify_work_input_source_locks", replan_once)
    assert admit(work)[0]["work_id"] == work.work_id
    assert len(checks) >= 2
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        deadline_monotonic=deadline(),
    ) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM pulsara_v3.prompt_queue_items WHERE id=%s",
                (work.work_id,),
            ).fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM pulsara_v3.agent_events WHERE subject_queue_item_id=%s AND event_type='PromptQueued'",
                (work.work_id,),
            ).fetchone()[0]
            == 1
        )


def test_waiting_work_is_not_idle_and_cancel_preserves_other_work(source):
    repository, root, admit = source
    predecessor = request()
    first = request(depends_on=(predecessor.work_id,))
    second = request(agent_id=first.agent_id, create=False)
    admit(predecessor, first, second)
    repository.cancel_agent_requests(
        root.guard,
        agent_id=first.agent_id,
        work_id=first.work_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    work = repository.query_agent_work(
        root_session_id=root.guard.session_id,
        work_id=second.work_id,
        deadline_monotonic=deadline(),
    )
    assert work["status"] == "queued"
    assert "profile" not in work
    assert (
        repository.mark_agent_idle(
            session_id=predecessor.agent_id, at=now(), deadline_monotonic=deadline()
        )
        is None
    )
    rows = repository.cancel_agent_requests(
        root.guard,
        agent_id=first.agent_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    assert [x["work_id"] for x in rows] == [second.work_id]


def test_foreign_root_cannot_dispatch_into_or_cancel_an_agent(
    source, stage2_migrated_postgres_database
):
    repository, root, admit = source
    other = repository.acquire_host_writer(
        intent="NEW",
        session_id=random_id("session"),
        workspace_id=random_id("workspace"),
        writer_owner_id=random_id("host"),
        lease_seconds=300,
        deadline_monotonic=deadline(),
    )
    child = request()
    admit(child)
    assert (
        repository.query_agent_work(
            root_session_id=other.guard.session_id,
            work_id=child.work_id,
            deadline_monotonic=deadline(),
        )
        is None
    )
    with pytest.raises(Exception, match="does not belong"):
        repository.cancel_agent_requests(
            other.guard,
            agent_id=child.agent_id,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )
    # Even the real ROOT guard only authorizes queue admission/cancellation in its member session.
    from pulsara_agent.conversation_kernel.vocabulary import (
        CommittedEventType,
        SubjectSlot,
    )

    with pytest.raises(Exception, match="only accept or cancel"):
        with repository._writer_transaction(
            root.guard, deadline_monotonic=deadline()
        ) as c:
            repository._append_events(
                c,
                root.guard,
                workspace_id=repository.read_agent_runtime_state(
                    session_id=child.agent_id, deadline_monotonic=deadline()
                )["workspace_id"],
                owned_session_id=child.agent_id,
                drafts=(
                    repository._event(
                        CommittedEventType.TURN_COMPLETED,
                        SubjectSlot.TURN,
                        random_id("turn"),
                        session_id=child.agent_id,
                        occurrence_key="",
                        occurred_at=now(),
                        actor_kind="runtime",
                        actor_id="test",
                        payload={},
                    ),
                ),
            )
    assert (
        repository.query_agent_work(
            root_session_id=root.guard.session_id,
            work_id=child.work_id,
            deadline_monotonic=deadline(),
        )["status"]
        == "queued"
    )


def test_start_cancel_race_has_one_actual_stage(source):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    repository, root, admit = source
    child = request()
    admit(child)
    state = repository.read_agent_runtime_state(
        session_id=child.agent_id, deadline_monotonic=deadline()
    )
    lease = repository.acquire_host_writer(
        intent="EXISTING",
        session_id=child.agent_id,
        workspace_id=state["workspace_id"],
        writer_owner_id=random_id("host"),
        lease_seconds=300,
        deadline_monotonic=deadline(),
    )
    candidate = repository.prepare_prompt_head_consumption(
        session_id=child.agent_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    gate = Barrier(2)

    def consume():
        gate.wait()
        return repository.consume_prepared_prompt_head(
            lease.guard,
            candidate=candidate,
            deadline_monotonic=deadline(),
        )

    def cancel():
        gate.wait()
        return repository.cancel_agent_requests(
            root.guard,
            agent_id=child.agent_id,
            work_id=child.work_id,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        started = pool.submit(consume)
        cancelled = pool.submit(cancel)
        result = started.result()
        cancelled.result()
    actual = repository.query_agent_work(
        root_session_id=root.guard.session_id,
        work_id=child.work_id,
        deadline_monotonic=deadline(),
    )
    assert actual["status"] in {"running", "stopped"}
    assert (actual["turn_id"] is None) == (actual["status"] == "stopped")
    assert (result is None) == (actual["status"] == "stopped")
    if result is not None:
        assert result.kind.value == "FULL"
        assert (
            repository.confirm_prepared_prompt_head_consumption(
                candidate=candidate, deadline_monotonic=deadline()
            ).kind.value
            == "FULL"
        )


def test_root_deletion_cascades_only_owned_members(source):
    repository, root, admit = source
    a = request()
    b = request()
    admit(a, b)
    la, _ = start(repository, a)
    with pytest.raises(Exception, match="owned Agent has a live writer"):
        repository.delete_session(
            session_id=root.guard.session_id,
            memory_domain_id="u_local",
            closed_writer=root.guard,
            deadline_monotonic=deadline(),
            required_lifecycle=None,
        )
    repository.release_host_writer(la.guard, deadline_monotonic=deadline())
    assert (
        repository.delete_session(
            session_id=b.agent_id,
            memory_domain_id="u_local",
            closed_writer=None,
            deadline_monotonic=deadline(),
            required_lifecycle=None,
        )
        == "DELETED"
    )
    assert repository.canonical_session_exists(
        session_id=root.guard.session_id,
        memory_domain_id="u_local",
        deadline_monotonic=deadline(),
    )
    assert (
        repository.delete_session(
            session_id=root.guard.session_id,
            memory_domain_id="u_local",
            closed_writer=root.guard,
            deadline_monotonic=deadline(),
            required_lifecycle=None,
        )
        == "DELETED"
    )
    assert not repository.canonical_session_exists(
        session_id=a.agent_id, memory_domain_id="u_local", deadline_monotonic=deadline()
    )


def test_explicit_agent_message_survives_sender_deletion_and_confirms_exact_target(
    source,
):
    repository, root, admit = source
    child = request()
    admit(child)
    lease, candidate = start(repository, child)
    finish(repository, lease, candidate, "Complete real final body.")
    final = repository.query_agent_work(
        root_session_id=root.guard.session_id,
        work_id=child.work_id,
        deadline_monotonic=deadline(),
    )["final"]
    assert final == "Complete real final body."
    delivery_id = derive_id(
        "queue", "explicit-agent-message", root.guard.session_id, child.work_id
    )
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR, deadline_monotonic=deadline()
    ) as c:
        root_turn = c.execute(
            "SELECT id FROM pulsara_v3.turns WHERE session_id=%s AND status='RUNNING'",
            (root.guard.session_id,),
        ).fetchone()[0]
    delivered = repository.enqueue_agent_steer(
        root.guard,
        target_turn_id=root_turn,
        queue_item_id=delivery_id,
        source_session_id=child.agent_id,
        source_work_id=child.work_id,
        text=final,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    assert delivered["status"] == "PENDING"
    repository.release_host_writer(lease.guard, deadline_monotonic=deadline())
    repository.delete_session(
        session_id=child.agent_id,
        memory_domain_id="u_local",
        closed_writer=lease.guard,
        deadline_monotonic=deadline(),
        required_lifecycle=None,
    )
    confirmed = repository.enqueue_agent_steer(
        root.guard,
        target_turn_id=root_turn,
        queue_item_id=delivery_id,
        source_session_id=child.agent_id,
        source_work_id=child.work_id,
        text=final,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    assert (
        confirmed["id"] == delivered["id"] and confirmed["target_turn_id"] == root_turn
    )
    with pytest.raises(
        ConversationKernelConflict, match="message request identity was reused"
    ):
        repository.enqueue_agent_steer(
            root.guard,
            target_turn_id=random_id("turn"),
            queue_item_id=delivery_id,
            source_session_id=child.agent_id,
            source_work_id=child.work_id,
            text=final,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )
    facts = repository.read_pending_prompt_steer_facts(
        session_id=root.guard.session_id,
        target_turn_id=root_turn,
        maximum_items=8,
        deadline_monotonic=deadline(),
    )
    fact = next(x for x in facts if x.queue_item_id == delivery_id)
    assert fact.command_id is None and fact.input_origin.value == "AGENT_MESSAGE"
    actual = repository.hydrate_pending_prompt_steer(
        fact=fact, deadline_monotonic=deadline()
    )
    assert "".join(p.text for p in actual.content.parts) == final


def test_automatic_retirement_rechecks_admission_under_the_same_postgres_lock(
    source, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Event
    from time import sleep

    repository, root, admit = source
    child = request()
    admit(child)
    repository.cancel_agent_requests(
        root.guard,
        agent_id=child.agent_id,
        work_id=child.work_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    idle_at = now() - timedelta(days=4)
    assert (
        repository.mark_agent_idle(
            session_id=child.agent_id, at=idle_at, deadline_monotonic=deadline()
        )
        == idle_at
    )
    # The retirement scan observed eligibility before this new acceptance.
    observed = repository.read_agent_runtime_state(
        session_id=child.agent_id, deadline_monotonic=deadline()
    )
    assert observed["idle_since"] == idle_at and not observed["has_pending_work"]
    following = request(agent_id=child.agent_id, create=False)
    published_in_transaction, release_commit = Event(), Event()
    append = repository._agent_queue_event

    def pause_after_admission(*args, **kwargs):
        append(*args, **kwargs)
        if args[4] == following.work_id:
            published_in_transaction.set()
            assert release_commit.wait(10), (
                "test did not release the admitted request transaction"
            )

    monkeypatch.setattr(repository, "_agent_queue_event", pause_after_admission)
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = pool.submit(admit, following)
        assert published_in_transaction.wait(10)
        retired = pool.submit(
            repository.delete_session,
            session_id=child.agent_id,
            memory_domain_id="u_local",
            closed_writer=None,
            required_lifecycle=None,
            idle_before=now() - timedelta(days=3),
            deadline_monotonic=deadline(),
        )
        try:
            # Verify real database contention while the old idle snapshot is
            # still visible and the acceptance transaction owns admission.
            wait_deadline = monotonic() + 5
            blocked = False
            while monotonic() < wait_deadline:
                with repository.connection_provider.connection(
                    lane=PostgresConnectionLane.INSPECTOR, deadline_monotonic=deadline()
                ) as c:
                    blocked = c.execute("""SELECT EXISTS(SELECT 1 FROM pg_locks l
                        JOIN pg_stat_activity a ON a.pid=l.pid
                        WHERE a.datname=current_database() AND l.locktype='advisory' AND NOT l.granted)""").fetchone()[
                        0
                    ]
                if blocked:
                    break
                sleep(0.01)
            assert blocked and not retired.done()
        finally:
            release_commit.set()
        assert accepted.result()[0]["work_id"] == following.work_id
        assert retired.result() == "NOT_IDLE"
    work = repository.query_agent_work(
        root_session_id=root.guard.session_id,
        work_id=following.work_id,
        deadline_monotonic=deadline(),
    )
    assert work["status"] == "queued" and work["turn_id"] is None
    assert (
        repository.read_agent_runtime_state(
            session_id=child.agent_id, deadline_monotonic=deadline()
        )["idle_since"]
        is None
    )


def test_automatic_retirement_requires_continuous_idle_but_explicit_delete_does_not(
    source,
):
    from datetime import timedelta

    repository, root, admit = source
    child = request()
    admit(child)
    repository.cancel_agent_requests(
        root.guard,
        agent_id=child.agent_id,
        work_id=child.work_id,
        occurred_at=now(),
        actor_id="test",
        deadline_monotonic=deadline(),
    )
    repository.mark_agent_idle(
        session_id=child.agent_id,
        at=now() - timedelta(hours=2),
        deadline_monotonic=deadline(),
    )
    assert (
        repository.delete_session(
            session_id=child.agent_id,
            memory_domain_id="u_local",
            closed_writer=None,
            required_lifecycle=None,
            idle_before=now() - timedelta(days=3),
            deadline_monotonic=deadline(),
        )
        == "NOT_IDLE"
    )
    repository.mark_agent_idle(
        session_id=child.agent_id, idle=False, deadline_monotonic=deadline()
    )
    repository.mark_agent_idle(
        session_id=child.agent_id,
        at=now() - timedelta(days=4),
        deadline_monotonic=deadline(),
    )
    assert (
        repository.delete_session(
            session_id=child.agent_id,
            memory_domain_id="u_local",
            closed_writer=None,
            required_lifecycle=None,
            idle_before=now() - timedelta(days=3),
            deadline_monotonic=deadline(),
        )
        == "DELETED"
    )
    # The user-deletion path retains its existing authority over pending work.
    explicit = request()
    admit(explicit)
    assert (
        repository.delete_session(
            session_id=explicit.agent_id,
            memory_domain_id="u_local",
            closed_writer=None,
            required_lifecycle=None,
            deadline_monotonic=deadline(),
        )
        == "DELETED"
    )


@pytest.mark.parametrize(
    "record",
    [
        {"kind": "log", "text": "exact\nCell output"},
        {"kind": "log", "text": "\ud800"},
        {"kind": "return", "text": ""},
        {
            "kind": "error",
            "error": {"name": "Error", "message": "exact\nerror", "causes": [None, 3]},
        },
        {
            "kind": "tool_result",
            "sequence": 2,
            "tool_name": "send_agent_message",
            "state": "ERROR",
            "result": {"status": "ERROR", "content": []},
        },
    ],
)
@pytest.mark.parametrize("delivery", ["steer", "turn"])
def test_cell_output_is_owned_once_and_ingress_confirmation_reads_consumed_entry(
    source, record, delivery
):
    from pulsara_agent.conversation_kernel.steer import PreparedCellOutputIngress
    from pulsara_agent.conversation_kernel._repository.queue_content import (
        read_input_owner,
    )

    repository, root, _ = source
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        origin = connection.execute(
            """SELECT a.id, i.turn_id, s.workspace_id FROM pulsara_v3.tool_execution_attempts a
               JOIN pulsara_v3.tool_invocations i ON i.session_id=a.session_id AND i.id=a.invocation_id
               JOIN pulsara_v3.sessions s ON s.id=i.session_id
               WHERE i.session_id=%s AND i.source_kind='MODEL_TOOL_CALL'""",
            (root.guard.session_id,),
        ).fetchone()
    if delivery == "turn":
        assert repository.interrupt_turn(
            root.guard,
            turn_id=origin["turn_id"],
            reason="USER_INTERRUPT",
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )
    if record.get("kind") in {"log", "return"}:
        record = {
            "kind": record["kind"],
            "values": [{"type": "text", "value": record["text"]}],
        }
    elif record.get("kind") == "tool_result":
        record = {
            "kind": "tool_result",
            "tool_name": record["tool_name"],
            "value": record["result"],
        }
    value = repository.prepare_cell_output_content(
        cell_id=random_id("cell"),
        source_turn_id=origin["turn_id"],
        source_exec_attempt_id=origin["id"],
        record_sequence=1,
        record=record,
        deadline_monotonic=deadline(),
    )
    ingress = PreparedCellOutputIngress(
        root.guard.session_id, origin["workspace_id"], value, now(), "test"
    )
    accepted = repository.enqueue_cell_output(
        root.guard, candidate=ingress, deadline_monotonic=deadline()
    )
    assert accepted.queue_item_id == ingress.queue_item_id
    if record == {"kind": "log", "values": [{"type": "text", "value": "\ud800"}]}:
        alias = replace(
            value,
            record={"kind": "log", "content": [{"type": "text", "value": r"\ud800"}]},
        )
        assert alias.body == value.body and alias.storage_parts != value.storage_parts
        assert alias != value
        conflict = repository.confirm_cell_output_ingress(
            candidate=replace(ingress, content=alias), deadline_monotonic=deadline()
        )
        assert conflict.kind.value == "CONFLICT"
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        before = read_content_parts(connection, queue_item_id=ingress.queue_item_id)
        assert len(before) == 1 and before[0].type == "text"
        assert before[0].value == value.storage_parts[0]["value"]
    if delivery == "steer":
        facts = repository.read_pending_prompt_steer_facts(
            session_id=root.guard.session_id,
            target_turn_id=origin["turn_id"],
            deadline_monotonic=deadline(),
        )
        fact = next(
            item for item in facts if item.queue_item_id == ingress.queue_item_id
        )
        assert (
            repository.hydrate_pending_prompt_steer(
                fact=fact, deadline_monotonic=deadline()
            ).content.parts
            == value.content.parts
        )
        with repository._writer_transaction(
            root.guard, deadline_monotonic=deadline()
        ) as connection:
            repository._consume_plan_terminal_inputs(
                connection,
                root.guard,
                turn_id=origin["turn_id"],
                workspace_id=origin["workspace_id"],
            )
    else:
        candidate = repository.prepare_prompt_head_consumption(
            session_id=root.guard.session_id,
            occurred_at=now(),
            actor_id="test",
            deadline_monotonic=deadline(),
        )
        assert (
            candidate is not None
            and candidate.canonical_prompt.content.parts == value.content.parts
        )
        consumed = repository.consume_prepared_prompt_head(
            root.guard, candidate=candidate, deadline_monotonic=deadline()
        )
        assert consumed.kind.value == "FULL"
        group = consumed.accepted.started_input_group
        assert group.ordered_items[0].content == value.content.parts
        assert (
            repository.confirm_prepared_prompt_head_consumption(
                candidate=candidate, deadline_monotonic=deadline()
            ).kind.value
            == "FULL"
        )
    with repository.connection_provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=deadline(),
    ) as connection:
        row = connection.execute(
            "SELECT * FROM pulsara_v3.prompt_queue_items WHERE id=%s",
            (ingress.queue_item_id,),
        ).fetchone()
        assert read_content_parts(connection, queue_item_id=ingress.queue_item_id) == ()
        assert (
            read_content_parts(connection, entry_id=row["consumed_entry_id"]) == before
        )
        assert (
            read_input_owner(
                connection, row=row, queue_item_id=ingress.queue_item_id
            ).body
            == value.body
        )
    confirmed = repository.confirm_cell_output_ingress(
        candidate=ingress, deadline_monotonic=deadline()
    )
    assert confirmed.kind.value == "FULL_COMPATIBLE"
    assert confirmed.status == "CONSUMED"


def test_work_wait_reads_exact_ids_in_one_ordered_metadata_snapshot(
    source, monkeypatch
):
    repository, root, admit = source
    first = request()
    queued = request(agent_id=first.agent_id, create=False)
    admit(first, queued)
    lease, candidate = start(repository, first)
    monkeypatch.setattr(
        repository,
        "_agent_work_value",
        lambda *args: pytest.fail("wait hydrated a Work body"),
    )
    rows = repository.read_work_wait_states(
        root_session_id=root.guard.session_id,
        work_ids=(queued.work_id, first.work_id),
        deadline_monotonic=deadline(),
    )
    assert rows == (
        {"agent_id": first.agent_id, "work_id": queued.work_id, "status": "queued"},
        {"agent_id": first.agent_id, "work_id": first.work_id, "status": "running"},
    )


def test_query_scope_reads_all_retained_works_without_a_source_display_page(source):
    repository, root, admit = source
    first = request()
    admit(first)
    requests = [request(agent_id=first.agent_id, create=False) for _ in range(70)]
    for offset in range(0, len(requests), 16):
        admit(*requests[offset : offset + 16])
    rows = repository.list_query_agent_works(
        root_session_id=root.guard.session_id,
        observer_session_id=root.guard.session_id,
        agent_id=first.agent_id,
        limit=None,
        deadline_monotonic=deadline(),
    )
    assert [row["work_id"] for row in rows] == [
        first.work_id,
        *[item.work_id for item in requests],
    ]


@pytest.mark.parametrize("large_image", [False,True])
def test_real_node_explicit_images_normalize_once_and_transfer_with_cell_sources(
    source,large_image,
):
    import asyncio
    from io import BytesIO
    from PIL import Image
    from pulsara_agent.code_mode.host import CodeModeHost
    from pulsara_agent.code_mode.contracts import CodeModeToolResult
    from pulsara_agent.conversation_kernel.prompt_content import freeze_canonical_prompt
    from pulsara_agent.conversation_kernel.prompt_storage import publish_prompt_images
    from pulsara_agent.conversation_kernel.steer import PreparedCellOutputIngress
    from pulsara_agent.llm.input import LLMImagePart

    repository, root, _ = source
    buffer = BytesIO()
    if large_image:
        import random
        width,height=2048,1536
        Image.frombytes("RGB",(width,height),random.Random(0).randbytes(width*height*3)).save(buffer,format="PNG")
        assert len(buffer.getvalue()) > 8<<20
    else:
        width,height=8,6
        Image.new("RGB",(width,height),"navy").save(buffer,format="PNG")
    prompt = freeze_canonical_prompt(
        FrozenPromptContent((LLMImagePart("image/png", buffer.getvalue(), width, height),))
    )
    with repository._writer_transaction(
        root.guard, deadline_monotonic=deadline()
    ) as connection:
        publish_prompt_images(connection, prompt=prompt)
        origin = connection.execute(
            """SELECT a.id,i.turn_id,s.workspace_id FROM pulsara_v3.tool_execution_attempts a
            JOIN pulsara_v3.tool_invocations i ON i.session_id=a.session_id AND i.id=a.invocation_id
            JOIN pulsara_v3.sessions s ON s.id=i.session_id WHERE i.session_id=%s AND i.source_kind='MODEL_TOOL_CALL' """,
            (root.guard.session_id,),
        ).fetchone()
    image = {
        "type": "image",
        "value": {
            "kind": "IMAGE_REF",
            "image_ref": prompt.image_occurrences[0].image.image_ref,
        },
    }
    missing = {
        "type": "image",
        "value": {"kind": "IMAGE_REF", "image_ref": random_id("image")},
    }
    business = {
        "meta": {"status": "SUCCESS"},
        "content": [{"type": "object", "value": {"nested": [image, missing, image]}}],
    }

    async def scenario():
        host = CodeModeHost()
        prepared = []

        async def prepare(lease):
            content = await asyncio.to_thread(
                repository.prepare_cell_output_content,
                cell_id=lease.cell_id,
                source_turn_id=lease.source_turn_id,
                source_exec_attempt_id=lease.source_exec_attempt_id,
                record_sequence=lease.record_sequence,
                record=lease.record,
                deadline_monotonic=deadline(),
            )
            prepared.append(content)
            return content

        quoted=[]
        async def quote(lease):
            value=await asyncio.to_thread(repository.quote_cell_output_content,record=lease.record,deadline_monotonic=deadline())
            quoted.append(value)
            return value
        host.set_output_preparer(prepare,quote=quote)

        async def invoke(_):
            return CodeModeToolResult(value=business)

        try:
            cell = await host.start(
                source="const value=await tools.sample({}); console.log(value);",
                source_exec_attempt_id=origin["id"],
                turn_id=origin["turn_id"],
                snapshot=object(),
                decision_available=False,
                tool_catalog={
                    "decide": {"parameters": {}},
                    "sample": {"parameters": {}},
                },
                invoke=invoke,
            )
            await host.wait_state(cell, 30_000)
            lease = await host.lease_output(cell)
            assert lease is not None and lease.content is prepared[0]
            assert await host.lease_output(cell) is lease
            assert len(prepared) == 1
            content = lease.content
            assert len(quoted)==1
            assert quoted[0]==content.resource_quote.canonical_expanded_bytes
            if large_image:
                assert quoted[0]>16<<20
            assert [
                part["value"]
                for part in content.storage_parts
                if part["type"] == "image"
            ] == [image["value"], image["value"]]
            text = "".join(
                part["value"]
                for part in content.storage_parts
                if part["type"] == "text"
            )
            assert (
                missing["value"]["image_ref"] in text
                and "不可用" in text
                and "nested" in text
            )
            candidate = PreparedCellOutputIngress(
                root.guard.session_id, origin["workspace_id"], content, now(), "test"
            )
            repository.enqueue_cell_output(
                root.guard, candidate=candidate, deadline_monotonic=deadline()
            )
            from pulsara_agent.conversation_kernel.steer_consumption import SteerConsumptionCoordinator
            from types import SimpleNamespace
            pending=repository.read_pending_prompt_steer_facts(session_id=root.guard.session_id,
                target_turn_id=origin["turn_id"],deadline_monotonic=deadline())
            selected=tuple(item for item in pending if item.queue_item_id==candidate.queue_item_id)
            assert len(selected)==1
            async def actual_io(operation,*args,**kwargs):
                return await asyncio.to_thread(operation,*args,**kwargs)
            hydrator=SteerConsumptionCoordinator.__new__(SteerConsumptionCoordinator)
            hydrator._repository=repository
            hydrator._io=SimpleNamespace(run=actual_io)
            hydrated=await hydrator.hydrate_pending(selected,deadline=deadline())
            assert len(hydrated)==1
            assert hydrated[0][1].body==content.body
            assert hydrated[0][1].resource_quote==content.resource_quote
            if large_image:
                assert hydrated[0][1].resource_quote.canonical_expanded_bytes>16<<20
            with repository._writer_transaction(
                root.guard, deadline_monotonic=deadline()
            ) as connection:
                before = read_content_parts(
                    connection, queue_item_id=candidate.queue_item_id
                )
                assert [part.type for part in before].count("image") == 2
                repository._consume_plan_terminal_inputs(
                    connection,
                    root.guard,
                    turn_id=origin["turn_id"],
                    workspace_id=origin["workspace_id"],
                )
                row = connection.execute(
                    "SELECT * FROM pulsara_v3.prompt_queue_items WHERE id=%s",
                    (candidate.queue_item_id,),
                ).fetchone()
                assert (
                    read_content_parts(
                        connection, queue_item_id=candidate.queue_item_id
                    )
                    == ()
                )
                assert (
                    read_content_parts(connection, entry_id=row["consumed_entry_id"])
                    == before
                )
                assert (
                    row["source_cell_id"] == cell
                    and row["source_record_sequence"] == 1
                    and row["cell_output_kind"] == "log"
                )
            assert (
                repository.confirm_cell_output_ingress(
                    candidate=candidate, deadline_monotonic=deadline()
                ).kind.value
                == "FULL_COMPATIBLE"
            )
            await host.acknowledge_output(lease)
        finally:
            await host.aclose()

    asyncio.run(scenario())
