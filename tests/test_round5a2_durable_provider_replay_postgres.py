"""PostgreSQL atomicity and privilege tests for Round 5A.2 replay."""

from __future__ import annotations

from pulsara_agent.identity import random_id

from pulsara_agent.llm.input import FrozenPromptContent, LLMMessage, LLMTextPart, MessageRole

from datetime import datetime, timezone
from time import monotonic
from types import SimpleNamespace

import psycopg
from psycopg.rows import dict_row
import pytest

from pulsara_agent.conversation_kernel.contracts import InlineContent
from pulsara_agent.conversation_kernel.reader import CanonicalProviderInputReader
from pulsara_agent.conversation_kernel.repository import (
    AssistantTextBlock,
    ConversationKernelConflict,
    ConversationKernelRepository,
)
from pulsara_agent.llm.provider_replay import (
    build_prepared_durable_provider_assistant_replay,
)
from pulsara_agent.llm.request import (
    provider_assistant_public_projection_fingerprint,
)
from pulsara_agent.primitives.context import FrozenJsonObjectFact, freeze_json
from pulsara_agent.primitives.permission import DEFAULT_PERMISSION_MODE
from pulsara_agent.model_input.contracts import FrozenCompiledMessagePlacement
from pulsara_agent.model_input.provider_replay import (
    ProviderReplayHydrationError,
    ProviderReplayHydrationFailureKind,
    decode_provider_replay_fragment,
    freeze_provider_replay_manifest,
)
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from tests.support.postgres import verified_postgres_provider
from tests.support.model_config import (
    acquire_bound_test_writer,
    start_test_root_turn,
    test_model_binding,
    test_model_runtime,
    build_test_provider_replay_target,
)


pytestmark = pytest.mark.postgres


def _name(prefix: str) -> str:
    return random_id(prefix)


def _open_turn(repository: ConversationKernelRepository, lease):
    turn_id = _name("turn")
    start_test_root_turn(
        repository,
        lease.guard,
        command_id=_name("command"),
        turn_id=turn_id,
        entry_id=_name("entry"),
        context_binding_revision_id=_name("binding"),
        permission_snapshot_id=_name("permission"),
        requested_permission_mode=DEFAULT_PERMISSION_MODE,
        model_call_binding=test_model_binding(test_model_runtime()),
        content=FrozenPromptContent.text("prompt"),
        occurred_at=datetime.now(timezone.utc),
        deadline_monotonic=monotonic() + 30,
    )
    return turn_id, repository.prepare_provider_input_cut(
        lease.guard,
        turn_id=turn_id,
        deadline_monotonic=monotonic() + 30,
    )


def _native_candidate(
    *,
    session_id: str,
    workspace_id: str,
    entry_id: str,
    detail_count: int = 0,
    wire_api: str = "openai_chat_completions",
):
    message: dict[str, object] = {
        "role": "assistant",
        "content": "answer",
        "reasoning_content": "private-native-carrier",
    }
    if detail_count:
        message["reasoning_details"] = [
            {"ordinal": index} for index in range(detail_count)
        ]
    frozen = freeze_json(message)
    assert isinstance(frozen, FrozenJsonObjectFact)
    items = (frozen,)
    if wire_api == "openai_responses":
        from pulsara_agent.llm.adapters.openai.events import ProviderLiveItemBuilder
        from pulsara_agent.llm.adapters.openai.responses import (
            ResponsesCompletionAccumulator,
        )

        accumulator = ResponsesCompletionAccumulator(builder=ProviderLiveItemBuilder())
        reasoning = {
            "type": "reasoning",
            "id": "rs_provider",
            "summary": [],
            "encrypted_content": "done-opaque",
        }
        answer = {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "answer"}],
        }
        for index, item in enumerate((reasoning, answer)):
            accumulator.apply(
                {
                    "type": "response.output_item.done",
                    "output_index": index,
                    "item": item,
                }
            )
        accumulator.apply(
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {**reasoning, "encrypted_content": "different-terminal-opaque"},
                        {**answer, "id": "msg_provider", "phase": "final_answer"},
                    ],
                },
            }
        )
        items = accumulator.finish().completed_replay_payload.ordered_items
    target = build_test_provider_replay_target(
        wire_api=wire_api,
        transport_binding_id=wire_api,
    )
    return build_prepared_durable_provider_assistant_replay(
        session_id=session_id,
        workspace_id=workspace_id,
        assistant_entry_id=entry_id,
        target=target,
        public_projection_fingerprint=(
            provider_assistant_public_projection_fingerprint(
                text="answer", tool_calls=()
            )
        ),
        ordered_items=items,
    )


def _commit_arguments(
    repository,
    lease,
    *,
    workspace_id: str,
    detail_count: int = 0,
    wire_api: str = "openai_chat_completions",
):
    _turn_id, cut = _open_turn(repository, lease)
    entry_id = _name("entry")
    content = InlineContent.from_bytes(b"answer")
    blocks = (AssistantTextBlock(_name("block"), content),)
    replay = _native_candidate(
        session_id=lease.guard.session_id,
        workspace_id=workspace_id,
        entry_id=entry_id,
        detail_count=detail_count,
        wire_api=wire_api,
    )
    occurred_at = datetime.now(timezone.utc)
    return {
        "cut": cut,
        "entry_id": entry_id,
        "blocks": blocks,
        "provider_replay": replay,
        "complete_turn": True,
        "occurred_at": occurred_at,
        "actor_id": "model:test",
    }


@pytest.mark.parametrize(
    "wire_api,detail_count",
    (
        ("openai_chat_completions", 0),
        ("openai_chat_completions", 65_537),
        ("openai_responses", 0),
    ),
)
def test_round5a2_native_composite_confirms_exact_and_is_runtime_immutable(
    stage2_migrated_postgres_database,
    detail_count: int,
    wire_api: str,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    session_id = _name("session")
    workspace_id = _name("workspace")
    lease = acquire_bound_test_writer(
        repository,
        session_id=session_id,
        workspace_id=workspace_id,
        writer_owner_id=_name("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    arguments = _commit_arguments(
        repository,
        lease,
        workspace_id=workspace_id,
        detail_count=detail_count,
        wire_api=wire_api,
    )
    assert (
        repository.confirm_assistant_message_winner(
            lease.guard,
            **arguments,
            deadline_monotonic=monotonic() + 30,
        )
        is None
    )
    accepted = repository.commit_assistant_message(
        lease.guard,
        **arguments,
        deadline_monotonic=monotonic() + 30,
    )
    confirmed = repository.confirm_assistant_message_winner(
        lease.guard,
        **arguments,
        deadline_monotonic=monotonic() + 30,
    )
    assert confirmed == accepted
    # Read committed bytes through a new connection and the production replay
    # decoder: accepting >65K fragments must survive storage and next-call use.
    with provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        row_factory=dict_row,
        deadline_monotonic=monotonic() + 30,
    ) as connection:
        row = connection.execute(
            "SELECT id AS replay_id, assistant_entry_id, wire_api, codec_kind, "
            "provider_replay_contract_fingerprint, replay_target_fingerprint, "
            "public_projection_fingerprint, payload_digest, payload_size, "
            "item_count, fragment_fingerprint, payload_bytes "
            "FROM pulsara_v3.provider_assistant_replay_fragments "
            "WHERE session_id = %s AND assistant_entry_id = %s",
            (session_id, arguments["entry_id"]),
        ).fetchone()
    assert row is not None
    payload_bytes = bytes(row.pop("payload_bytes"))
    manifest = freeze_provider_replay_manifest(**row)
    decoded = decode_provider_replay_fragment(
        manifest=manifest,
        payload_bytes=payload_bytes,
    )
    assert decoded.payload_bytes == arguments["provider_replay"].payload_bytes
    if wire_api == "openai_responses":
        import json

        assert json.loads(decoded.payload_bytes) == [
            {
                "type": "reasoning",
                "id": "rs_provider",
                "summary": [],
                "encrypted_content": "done-opaque",
            },
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "answer"}],
                "id": "msg_provider",
                "phase": "final_answer",
            },
        ]
    with pytest.raises(ConversationKernelConflict):
        repository.confirm_assistant_message_winner(
            lease.guard,
            **{
                **arguments,
                "provider_replay": None,
            },
            deadline_monotonic=monotonic() + 30,
        )

    for statement, values in (
        (
            "UPDATE pulsara_v3.transcript_entries SET id = id "
            "WHERE session_id = %s AND id = %s",
            (session_id, arguments["entry_id"]),
        ),
        (
            "UPDATE pulsara_v3.provider_assistant_replay_fragments "
            "SET payload_digest = %s WHERE session_id = %s",
            ("sha256:" + "0" * 64, session_id),
        ),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(
                stage2_migrated_postgres_database.runtime_dsn
            ) as connection:
                connection.execute(statement, values)


def test_dispatch_reads_metadata_then_hydrates_only_selected_session_replay(
    stage2_migrated_postgres_database, monkeypatch,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    workspace_id = _name("workspace")
    lease = acquire_bound_test_writer(
        repository,
        session_id=_name("session"),
        workspace_id=workspace_id,
        writer_owner_id=_name("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    arguments = _commit_arguments(repository, lease, workspace_id=workspace_id)
    repository.commit_assistant_message(
        lease.guard, **arguments, deadline_monotonic=monotonic() + 30,
    )
    _, cut = _open_turn(repository, lease)
    reader = CanonicalProviderInputReader(provider)
    # Observe columns actually returned by PostgreSQL, including unused columns.
    execute = psycopg.Cursor.execute
    payload_reads = []

    def observe(cursor, *args, **kwargs):
        result = execute(cursor, *args, **kwargs)
        if any(field.name == "payload_bytes" for field in cursor.description or ()):
            payload_reads.append(cursor.rowcount)
        return result

    monkeypatch.setattr(psycopg.Cursor, "execute", observe)
    dispatch = reader.read_frozen_dispatch(cut, deadline_monotonic=monotonic() + 30)
    (manifest,) = dispatch.replay_manifest_cut.manifests
    assert manifest.replay_id == arguments["provider_replay"].replay_id
    assert not payload_reads
    compiled = SimpleNamespace(
        canonical_input_identity=dispatch.compile_snapshot.canonical_input.identity,
        messages=(LLMMessage(role=MessageRole.ASSISTANT, content=(LLMTextPart("answer"),)),),
        message_placements=(FrozenCompiledMessagePlacement(
            message_ordinal=0, origin_entry_id=arguments["entry_id"],
            origin_item_fingerprint="sha256:" + "a" * 64,
            within_origin_ordinal=0, role=MessageRole.ASSISTANT,
        ),),
    )

    def hydrate(endpoint="1"):
        return reader.hydrate_selected_provider_replays(
            dispatch_read=dispatch, compiled_input=compiled,
            replay_target=build_test_provider_replay_target(
                endpoint=endpoint, transport_binding_id="openai_chat_completions",
            ),
            deadline_monotonic=monotonic() + 30,
        )

    assert hydrate("different") is None
    assert not payload_reads
    hydration = hydrate()
    assert hydration.scope.session_id == lease.guard.session_id
    assert hydration.fragments == (arguments["provider_replay"].fragment(),)
    assert payload_reads == [1]
    other = acquire_bound_test_writer(
        repository,
        session_id=_name("session"),
        workspace_id=workspace_id,
        writer_owner_id=_name("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    _, other_cut = _open_turn(repository, other)
    other_dispatch = reader.read_frozen_dispatch(
        other_cut, deadline_monotonic=monotonic() + 30,
    )
    assert other_dispatch.replay_manifest_cut.manifests == ()
    compiled.canonical_input_identity = other_dispatch.compile_snapshot.canonical_input.identity
    with pytest.raises(ProviderReplayHydrationError) as raised:
        hydrate()
    assert raised.value.kind is ProviderReplayHydrationFailureKind.CANONICAL_CORRUPTION
    assert payload_reads == [1]


def test_round5a2_deferred_fk_rejects_replay_without_assistant(
    stage2_migrated_postgres_database,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    session_id = _name("session")
    workspace_id = _name("workspace")
    repository.acquire_host_writer(
        intent="NEW",
        session_id=session_id,
        workspace_id=workspace_id,
        writer_owner_id=_name("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    candidate = _native_candidate(
        session_id=session_id,
        workspace_id=workspace_id,
        entry_id=_name("entry"),
    )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with psycopg.connect(
            stage2_migrated_postgres_database.runtime_dsn
        ) as connection:
            connection.execute(
                """
                INSERT INTO pulsara_v3.provider_assistant_replay_fragments (
                    id, session_id, workspace_id, assistant_entry_id,
                    assistant_entry_kind,
                    wire_api, codec_kind, provider_replay_contract_fingerprint,
                    replay_target_fingerprint, public_projection_fingerprint,
                    payload_bytes, payload_digest, payload_size, item_count,
                    fragment_fingerprint
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    candidate.replay_id,
                    candidate.session_id,
                    candidate.workspace_id,
                    candidate.assistant_entry_id,
                    "ASSISTANT_MESSAGE",
                    candidate.wire_api,
                    candidate.codec_kind.value,
                    candidate.provider_replay_contract_fingerprint,
                    candidate.replay_target_fingerprint,
                    candidate.public_projection_fingerprint,
                    candidate.payload_bytes,
                    candidate.payload_digest,
                    candidate.payload_size,
                    candidate.item_count,
                    candidate.fragment_fingerprint,
                ),
            )


class _FailAfterReplayRepository(ConversationKernelRepository):
    failure = None

    def _append_events(self, *args, **kwargs):
        if self.failure is not None:
            raise self.failure
        return super()._append_events(*args, **kwargs)


def test_round5a2_transaction_failure_rolls_back_assistant_blocks_and_replay(
    stage2_migrated_postgres_database,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = _FailAfterReplayRepository(provider)
    session_id = _name("session")
    workspace_id = _name("workspace")
    lease = acquire_bound_test_writer(
        repository,
        session_id=session_id,
        workspace_id=workspace_id,
        writer_owner_id=_name("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    arguments = _commit_arguments(repository, lease, workspace_id=workspace_id)
    repository.failure = RuntimeError()
    with pytest.raises(RuntimeError) as raised:
        repository.commit_assistant_message(
            lease.guard,
            **arguments,
            deadline_monotonic=monotonic() + 30,
        )
    assert raised.value is repository.failure
    with provider.connection(
        lane=PostgresConnectionLane.INSPECTOR,
        deadline_monotonic=monotonic() + 30,
    ) as connection:
        assert connection.execute(
            "SELECT count(*) FROM pulsara_v3.transcript_entries "
            "WHERE session_id = %s AND id = %s",
            (session_id, arguments["entry_id"]),
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM pulsara_v3.content_parts "
            "WHERE session_id = %s AND entry_id = %s",
            (session_id, arguments["entry_id"]),
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM pulsara_v3.provider_assistant_replay_fragments "
            "WHERE session_id = %s AND assistant_entry_id = %s",
            (session_id, arguments["entry_id"]),
        ).fetchone() == (0,)
