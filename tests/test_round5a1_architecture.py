"""Replay admission and provider-independent dispatch boundaries."""

from __future__ import annotations

from pathlib import Path
from time import monotonic

import pytest

from pulsara_agent.identity import random_id
from pulsara_agent.llm.adapters.openai.responses import (
    RESPONSES_REPLAYABLE_OUTPUT_ITEM_TYPES,
)
from tests.test_stage3_5_architecture import _imports


PRODUCTION = Path(__file__).resolve().parents[1] / "src/pulsara_agent"
KERNEL = PRODUCTION / "conversation_kernel"


@pytest.mark.postgres
@pytest.mark.parametrize("wire_api", ["openai_chat_completions", "openai_responses"])
def test_replay_requires_the_exact_assistant_entry_and_session(
    stage2_migrated_postgres_database, wire_api,
):
    from pulsara_agent.conversation_kernel.repository import ConversationKernelRepository
    from tests.support.postgres import verified_postgres_provider
    from tests.test_conversation_fork import new_session, rows
    from tests.test_round5a2_durable_provider_replay_postgres import (
        _commit_arguments, _native_candidate,
    )

    repository = ConversationKernelRepository(
        verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    )
    lease = new_session(repository)
    workspace_id = repository.read_session_workspace_id(
        lease.guard, deadline_monotonic=monotonic() + 30,
    )
    arguments = _commit_arguments(repository, lease, workspace_id=workspace_id, wire_api=wire_api)
    session_id = lease.guard.session_id
    entry_id = arguments["entry_id"]
    for session, entry in ((session_id, random_id("entry")), (random_id("session"), entry_id)):
        other = _native_candidate(
            session_id=session, workspace_id=workspace_id, entry_id=entry, wire_api=wire_api,
        )
        with pytest.raises(ValueError):
            repository.commit_assistant_message(
                lease.guard, **dict(arguments, provider_replay=other),
                deadline_monotonic=monotonic() + 30,
            )
        assert repository.confirm_assistant_message_winner(
            lease.guard, **arguments, deadline_monotonic=monotonic() + 30,
        ) is None

    repository.commit_assistant_message(
        lease.guard, **arguments, deadline_monotonic=monotonic() + 30,
    )
    assert rows(
        repository,
        """SELECT assistant_entry_id, payload_bytes
           FROM pulsara_v3.provider_assistant_replay_fragments WHERE session_id=%s""",
        (session_id,),
    ) == [{"assistant_entry_id": entry_id, "payload_bytes": arguments["provider_replay"].payload_bytes}]


def test_round5a1_responses_replayable_output_items_are_closed() -> None:
    assert RESPONSES_REPLAYABLE_OUTPUT_ITEM_TYPES == {
        "reasoning",
        "message",
        "function_call",
    }


def test_provider_adapters_and_mcp_discovery_keep_separate_dependencies() -> None:
    for dependency in _imports(KERNEL / "mcp/supervisor.py"):
        assert not dependency.startswith("pulsara_agent.llm.adapters."), dependency

    # The foreground stream and settlement paths cannot initiate compaction.
    for relative in (
        "conversation_kernel/assistant_settlement.py",
        "conversation_kernel/direct_model.py",
        "llm/normalized_transport.py",
        "ports/provider_stream.py",
        "llm/adapters/openai/chat_completions.py",
        "llm/adapters/openai/responses.py",
    ):
        assert "pulsara_agent.conversation_kernel.compaction.coordinator" not in _imports(
            PRODUCTION / relative
        ), relative
