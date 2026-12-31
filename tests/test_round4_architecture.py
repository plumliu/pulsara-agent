"""Round 4 Plan/permission authority and subtraction architecture gates."""

from __future__ import annotations

from pathlib import Path
from typing import get_type_hints

import psycopg
from psycopg.rows import dict_row
import pytest

from pulsara_agent.conversation_kernel.vocabulary import (
    APPEND_GUARDS,
    COMMITTED_EVENT_DESCRIPTORS,
    AppendGuardKind,
    CommittedEventType,
    SubjectSlot,
)
from pulsara_agent.identity import random_id
from pulsara_agent.storage.migrations.manifest import CONVERSATION_KERNEL_RELATIONS
from tests.test_stage3_5_architecture import _imports


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src/pulsara_agent"
KERNEL = SOURCE / "conversation_kernel"

PLAN_DESCRIPTORS = {
    CommittedEventType.PLAN_WORKFLOW_ENTERED: SubjectSlot.PLAN_WORKFLOW,
    CommittedEventType.PLAN_QUESTION_ASKED: SubjectSlot.PLAN_INTERACTION,
    CommittedEventType.PLAN_QUESTION_ANSWERED: SubjectSlot.PLAN_INTERACTION,
    CommittedEventType.PLAN_DRAFT_SUBMITTED: SubjectSlot.PLAN_INTERACTION,
    CommittedEventType.PLAN_DRAFT_DECISION_ACCEPTED: SubjectSlot.PLAN_INTERACTION,
    CommittedEventType.PLAN_WORKFLOW_EXITED: SubjectSlot.PLAN_WORKFLOW,
    CommittedEventType.PLAN_CONTINUATION_ACCEPTED: SubjectSlot.ENTRY,
}


def test_round4_plan_events_bind_their_subjects_and_host_writer_guard() -> None:
    observed = {
        descriptor.event_type: descriptor
        for descriptor in COMMITTED_EVENT_DESCRIPTORS
        if descriptor.event_type in PLAN_DESCRIPTORS
    }
    assert set(observed) == set(PLAN_DESCRIPTORS)
    for event_type, subject_slot in PLAN_DESCRIPTORS.items():
        descriptor = observed[event_type]
        assert descriptor.subject_slot is subject_slot
        assert descriptor.append_guards == (AppendGuardKind.HOST_WRITER,)


@pytest.mark.postgres
def test_plan_has_one_active_workflow_and_one_open_interaction(
    stage2_migrated_postgres_database,
):
    from time import monotonic

    from pulsara_agent.conversation_kernel._repository.fork import _insert
    from tests.test_round4_plan_postgres import (
        _commit_plan_batch, _lease, _open_user_plan, _repository, _start_root,
    )

    db = stage2_migrated_postgres_database
    repository = _repository(db)
    lease = _lease(repository)
    workflow_id, _ = _open_user_plan(repository, lease)
    turn_id, _ = _start_root(repository, lease)
    prepared = _commit_plan_batch(
        repository, lease, turn_id=turn_id, workflow_id=workflow_id,
        workspace_id=repository.read_session_workspace_id(
            lease.guard, deadline_monotonic=monotonic() + 30,
        ),
        selected_tool_name="ask_plan_question",
        selected_arguments={"question": "Which path?", "options": []},
        expected_workflow_revision=1,
    )
    accepted = repository.accept_plan_tool_batch(
        lease.guard, candidate=prepared.candidate, deadline_monotonic=monotonic() + 30,
    )
    with psycopg.connect(db.runtime_dsn, row_factory=dict_row) as connection:
        workflow = connection.execute(
            "SELECT * FROM pulsara_v3.plan_workflows WHERE id=%s", (workflow_id,),
        ).fetchone()
        interaction = connection.execute(
            "SELECT * FROM pulsara_v3.plan_interactions WHERE id=%s", (accepted.interaction_id,),
        ).fetchone()
        assert workflow["status"] == "ACTIVE"
        assert interaction["status"] == "OPEN"
        # Use distinct row identities, ordinals and calls. Only the active
        # session or open workflow should conflict at insertion time.
        with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
            _insert(connection, "plan_workflows", dict(
                workflow, id=random_id("plan"), workflow_ordinal=workflow["workflow_ordinal"] + 1,
            ))
        with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
            _insert(connection, "plan_interactions", dict(
                interaction, id=random_id("plan-interaction"), tool_call_id=random_id("call"),
                interaction_ordinal=interaction["interaction_ordinal"] + 1,
            ))
        columns = connection.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema='pulsara_v3' AND table_name='turns' AND is_nullable='NO'"""
        ).fetchall()
        assert {"permission_snapshot_id", "permission_snapshot_fingerprint"} <= {
            row["column_name"] for row in columns
        }


def test_round4_compiler_has_no_repository_or_runtime_authority() -> None:
    pure_modules = (
        SOURCE / "model_input/contracts.py",
        SOURCE / "model_input/compiler.py",
        SOURCE / "model_input/lowering.py",
        KERNEL / "context_sources.py",
    )
    forbidden_roots = (
        "pulsara_agent.conversation_kernel.repository",
        "pulsara_agent.storage",
        "psycopg",
    )
    for path in pure_modules:
        imports = _imports(path)
        assert not any(
            imported == root or imported.startswith(root + ".")
            for imported in imports
            for root in forbidden_roots
        ), path


def test_round4_plan_uses_the_shared_append_guard_and_relations() -> None:
    assert APPEND_GUARDS == ("HostWriterGuard",)
    assert {"plan_workflows", "plan_interactions"} <= set(CONVERSATION_KERNEL_RELATIONS)


def test_round4_automatic_continuation_is_supplied_through_the_host_port() -> None:
    from pulsara_agent.conversation_kernel.plan_runtime import (
        AutomaticPlanContinuationPort, PlanToolBatchCoordinator,
    )
    from pulsara_agent.conversation_kernel.runner import ConversationKernelRunner

    runner = get_type_hints(ConversationKernelRunner.__init__)
    coordinator = get_type_hints(PlanToolBatchCoordinator.__init__)
    assert runner["automatic_plan_continuation"] == AutomaticPlanContinuationPort | None
    assert coordinator["automatic_continuation"] == AutomaticPlanContinuationPort | None
