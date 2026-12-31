"""Round 5A.2 durable provider replay contracts."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pulsara_agent.llm.provider_replay import (
    MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES,
    ProviderAssistantReplayCodecKind,
    build_prepared_durable_provider_assistant_replay,
    provider_replay_id,
    provider_replay_payload_bytes,
    project_provider_visible_reasoning,
)
from pulsara_agent.llm.input import LLMMessage, LLMTextPart, MessageRole
from pulsara_agent.llm.request import (
    provider_assistant_message_public_projection_fingerprint,
)
from pulsara_agent.model_input.contracts import (
    FrozenCompiledMessagePlacement,
    ModelInputScopeKind,
)
from pulsara_agent.model_input.continuity import ProviderInputContinuityScope
from pulsara_agent.ports.live_agent_event import ReasoningPresentationKind
from pulsara_agent.model_input.provider_replay import (
    decode_provider_replay_fragment,
    freeze_provider_replay_manifest,
    freeze_provider_replay_manifest_cut,
    select_compatible_provider_replay_manifests,
)
from pulsara_agent.ports.provider_stream import (
    freeze_provider_adapter_completed_replay_payload,
)
from pulsara_agent.primitives.context import (
    FrozenJsonObjectFact,
    freeze_json,
)
from pulsara_agent.process_credential_boundary import ProcessCredentialScrubSet
from tests.support.model_config import build_test_provider_replay_target


def _target(
    *,
    api: str = "openai_chat_completions",
    endpoint: str = "1",
    model: str = "model-a",
    binding: str | None = None,
):
    return build_test_provider_replay_target(
        wire_api=api,
        endpoint=endpoint,
        model_id=model,
        transport_binding_id=binding or api,
    )


def _frozen_object(value: dict[str, object]) -> FrozenJsonObjectFact:
    frozen = freeze_json(value)
    assert isinstance(frozen, FrozenJsonObjectFact)
    return frozen


def _candidate(
    item: FrozenJsonObjectFact,
    *,
    api: str = "openai_chat_completions",
):
    return build_prepared_durable_provider_assistant_replay(
        session_id='session:336wrfwkamrr3up6kjtsgvgcte',
        workspace_id='workspace:wdl6b3mtrkghwnvjo4an3ekbau',
        assistant_entry_id='entry:yizmduice57hcs52bz2usckgc4',
        target=_target(api=api),
        public_projection_fingerprint="sha256:" + "2" * 64,
        ordered_items=(item,),
    )


def _visualization_metadata_replay_input(*, model="model-a"):
    session_id = 'session:ithrg5jkytmdpwu4j3pjyomziu'
    assistant_entry_id = 'entry:blzvcxjwbvctrcbukdihh2ftim'
    revision_id = 'binding:67mceq5thnuwnjbyyblz5yjhbq'
    target = _target(model=model)
    assistant = LLMMessage(
        role=MessageRole.ASSISTANT,
        content=(LLMTextPart("public"),),
    )
    metadata = LLMMessage(
        role=MessageRole.USER,
        content=(
            LLMTextPart(
                '{"pulsara_visualizations":[{"visualization_ref":"sha256:'
                + "a" * 64
                + '"}]}'
            ),
        ),
    )
    frozen_item = _frozen_object(
        {"role": "assistant", "content": "public", "reasoning_content": "thought"}
    )
    candidate = build_prepared_durable_provider_assistant_replay(
        session_id=session_id,
        workspace_id='workspace:vertdndd53lvcqdkafjgh6t46i',
        assistant_entry_id=assistant_entry_id,
        target=target,
        public_projection_fingerprint=(
            provider_assistant_message_public_projection_fingerprint(assistant)
        ),
        ordered_items=(frozen_item,),
    )
    manifest = freeze_provider_replay_manifest(
        replay_id=candidate.replay_id,
        assistant_entry_id=assistant_entry_id,
        wire_api=candidate.wire_api,
        codec_kind=candidate.codec_kind.value,
        provider_replay_contract_fingerprint=(
            candidate.provider_replay_contract_fingerprint
        ),
        replay_target_fingerprint=candidate.replay_target_fingerprint,
        public_projection_fingerprint=candidate.public_projection_fingerprint,
        payload_digest=candidate.payload_digest,
        payload_size=candidate.payload_size,
        item_count=candidate.item_count,
        fragment_fingerprint=candidate.fragment_fingerprint,
    )
    cut = freeze_provider_replay_manifest_cut(
        session_id=session_id,
        scope=ProviderInputContinuityScope(
            session_id=session_id,
            scope_kind=ModelInputScopeKind.ROOT,
        ),
        context_binding_revision_id=revision_id,
        provider_input_through_sequence=2,
        manifests=(manifest,),
    )
    compiled_input = SimpleNamespace(
        canonical_input_identity=SimpleNamespace(
            session_id=session_id,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
            context_binding_revision_id=revision_id,
            provider_input_through_sequence=2,
        ),
        messages=(assistant, metadata),
        message_placements=(
            FrozenCompiledMessagePlacement(
                message_ordinal=0,
                origin_entry_id=assistant_entry_id,
                origin_item_fingerprint="sha256:" + "a" * 64,
                within_origin_ordinal=0,
                role=MessageRole.ASSISTANT,
            ),
            FrozenCompiledMessagePlacement(
                message_ordinal=1,
                origin_entry_id=assistant_entry_id,
                origin_item_fingerprint="sha256:" + "b" * 64,
                within_origin_ordinal=1,
                role=MessageRole.USER,
            ),
        ),
    )
    return target, cut, compiled_input, candidate.fragment()


def test_removed_visualization_metadata_carrier_is_rejected() -> None:
    target, cut, compiled_input, _ = _visualization_metadata_replay_input()
    with pytest.raises(ValueError):
        select_compatible_provider_replay_manifests(
            manifest_cut=cut, compiled_input=compiled_input, replay_target=target,
        )
    compiled_input.messages = compiled_input.messages[:1]
    compiled_input.message_placements = compiled_input.message_placements[:1]
    assert select_compatible_provider_replay_manifests(
        manifest_cut=cut, compiled_input=compiled_input, replay_target=target,
    ) == (cut.manifests, compiled_input.message_placements)


def test_incompatible_replay_is_skipped_before_assistant_shape_validation() -> None:
    _, cut, compiled_input, _ = _visualization_metadata_replay_input()
    assistant = compiled_input.messages[0]
    compiled_input.messages = (*compiled_input.messages, assistant)
    compiled_input.message_placements = (
        *compiled_input.message_placements,
        FrozenCompiledMessagePlacement(
            message_ordinal=2,
            origin_entry_id=cut.manifests[0].assistant_entry_id,
            origin_item_fingerprint="sha256:" + "c" * 64,
            within_origin_ordinal=2,
            role=MessageRole.ASSISTANT,
        ),
    )

    assert select_compatible_provider_replay_manifests(
        manifest_cut=cut,
        compiled_input=compiled_input,
        replay_target=_target(endpoint="different"),
    ) == ((), ())
    with pytest.raises(ValueError):
        select_compatible_provider_replay_manifests(
            manifest_cut=cut,
            compiled_input=compiled_input,
            replay_target=_target(),
        )


def test_round5a2_dogfood_report_scrubs_only_the_exact_configured_key() -> None:
    api_key = "dogfood-exact-secret"
    report = {
        "public_answer": "diagnostic body remains visible",
        "failure": {
            "message": f"provider echoed {api_key} inside a failure",
            "unrelated": "Authorization diagnostics remain observable",
        },
        f"provider-{api_key}": [api_key, "another-secret-is-not-the-api-key"],
    }

    scrub = ProcessCredentialScrubSet()
    scrub.observe(api_key)
    rendered = scrub.scrub_text(json.dumps(report, sort_keys=True))
    replacement = scrub.scrub_text(api_key)
    assert api_key not in rendered
    assert json.loads(rendered) == {
        "public_answer": report["public_answer"],
        "failure": {
            "message": f"provider echoed {replacement} inside a failure",
            "unrelated": report["failure"]["unrelated"],
        },
        f"provider-{replacement}": [replacement, "another-secret-is-not-the-api-key"],
    }
    assert api_key in json.dumps(report, sort_keys=True)


def test_round5a2_replay_target_is_closed_and_process_stable() -> None:
    baseline = _target()
    assert baseline == _target()
    assert (
        baseline.replay_target_fingerprint
        != _target(endpoint="3").replay_target_fingerprint
    )
    assert (
        baseline.replay_target_fingerprint
        != _target(model="model-b").replay_target_fingerprint
    )
    assert (
        baseline.replay_target_fingerprint
        != _target(binding="other-chat-binding").replay_target_fingerprint
    )
    responses = _target(api="openai_responses")
    assert baseline.replay_target_fingerprint != responses.replay_target_fingerprint
    assert (
        baseline.codec_kind
        is ProviderAssistantReplayCodecKind.CHAT_CLOSED_REASONING_FIELDS
    )
    assert (
        responses.codec_kind
        is ProviderAssistantReplayCodecKind.RESPONSES_EXACT_OUTPUT_ITEMS
    )


def test_round5a2_private_body_roundtrips_without_repr_disclosure() -> None:
    sentinel = "private-round5a2-sentinel"
    item = _frozen_object(
        {
            "role": "assistant",
            "content": "public",
            "reasoning_content": sentinel,
        }
    )
    adapter_payload = freeze_provider_adapter_completed_replay_payload(
        codec_kind=ProviderAssistantReplayCodecKind.CHAT_CLOSED_REASONING_FIELDS,
        ordered_items=(item,),
    )
    candidate = _candidate(item)
    fragment = candidate.fragment()
    manifest = freeze_provider_replay_manifest(
        replay_id=provider_replay_id(
            session_id=candidate.session_id,
            assistant_entry_id=candidate.assistant_entry_id,
            wire_api=candidate.wire_api,
        ),
        assistant_entry_id=candidate.assistant_entry_id,
        wire_api=candidate.wire_api,
        codec_kind=candidate.codec_kind.value,
        provider_replay_contract_fingerprint=(
            candidate.provider_replay_contract_fingerprint
        ),
        replay_target_fingerprint=candidate.replay_target_fingerprint,
        public_projection_fingerprint=candidate.public_projection_fingerprint,
        payload_digest=candidate.payload_digest,
        payload_size=candidate.payload_size,
        item_count=candidate.item_count,
        fragment_fingerprint=candidate.fragment_fingerprint,
    )
    decoded = decode_provider_replay_fragment(
        manifest=manifest,
        payload_bytes=candidate.payload_bytes,
    )
    assert decoded == fragment
    for carrier in (adapter_payload, candidate, fragment, decoded):
        assert sentinel not in repr(carrier)


def test_provider_visible_chat_reasoning_is_derived_from_exact_replay_text() -> None:
    candidate = _candidate(
        _frozen_object(
            {
                "role": "assistant",
                "content": "public",
                "reasoning_content": "full provider reasoning",
                "reasoning_details": [{"encrypted": "opaque"}],
            }
        )
    )

    projected = project_provider_visible_reasoning(
        codec_kind=candidate.codec_kind,
        payload_bytes=candidate.payload_bytes,
        expected_payload_digest=candidate.payload_digest,
        expected_payload_size=candidate.payload_size,
        expected_item_count=candidate.item_count,
    )

    assert [(item.presentation_kind, item.text) for item in projected] == [
        (ReasoningPresentationKind.FULL, "full provider reasoning")
    ]


def test_provider_visible_chat_top_level_reasoning_alias_is_not_duplicated() -> None:
    candidate = _candidate(
        _frozen_object(
            {
                "role": "assistant",
                "content": "answer",
                "reasoning_content": "same reasoning",
                "reasoning": "same reasoning",
            }
        )
    )
    projected = project_provider_visible_reasoning(
        codec_kind=candidate.codec_kind,
        payload_bytes=candidate.payload_bytes,
        expected_payload_digest=candidate.payload_digest,
        expected_payload_size=candidate.payload_size,
        expected_item_count=candidate.item_count,
    )
    assert [(item.presentation_kind, item.text) for item in projected] == [
        (ReasoningPresentationKind.FULL, "same reasoning")
    ]


@pytest.mark.parametrize(
    "mirror", [None, "summary one", "summary onepublic thinking", "different text"]
)
def test_provider_visible_chat_details_preserve_fragments_kinds_and_exact_mirror_dedup(
    mirror,
) -> None:
    message = {
        "role": "assistant",
        "content": "answer",
        "reasoning_details": [
            {
                "type": "reasoning.summary",
                "summary": "summary ",
                "index": 0,
                "id": "rs:one",
            },
            {"type": "reasoning.summary", "summary": "one", "index": 0},
            {"type": "reasoning.text", "text": "public thinking", "index": 1},
            {"type": "reasoning.encrypted", "data": "opaque", "text": "not public"},
            {"type": "unknown", "summary": "not public"},
            {"type": "reasoning.text", "text": None},
        ],
    }
    if mirror is not None:
        message["reasoning"] = mirror
    candidate = _candidate(_frozen_object(message))
    projected = project_provider_visible_reasoning(
        codec_kind=candidate.codec_kind,
        payload_bytes=candidate.payload_bytes,
        expected_payload_digest=candidate.payload_digest,
        expected_payload_size=candidate.payload_size,
        expected_item_count=candidate.item_count,
    )
    expected = [
        (ReasoningPresentationKind.SUMMARY, "summary one"),
        (ReasoningPresentationKind.FULL, "public thinking"),
    ]
    if mirror == "different text":
        expected.append((ReasoningPresentationKind.FULL, mirror))
    assert [(block.presentation_kind, block.text) for block in projected] == expected
    assert json.loads(candidate.payload_bytes) == [message]


def test_provider_visible_responses_reasoning_preserves_each_summary_and_content_part() -> (
    None
):
    candidate = _candidate(
        _frozen_object(
            {
                "type": "reasoning",
                "id": "reasoning:1",
                "status": "completed",
                "summary": [
                    {"type": "summary_text", "text": "first summary"},
                    {"type": "summary_text", "text": "second summary"},
                ],
                "content": [
                    {"type": "reasoning_text", "text": "first reasoning"},
                    {"type": "reasoning_text", "text": "second reasoning"},
                ],
                "encrypted_content": "opaque-carrier-is-not-product-text",
            }
        ),
        api="openai_responses",
    )

    projected = project_provider_visible_reasoning(
        codec_kind=candidate.codec_kind,
        payload_bytes=candidate.payload_bytes,
        expected_payload_digest=candidate.payload_digest,
        expected_payload_size=candidate.payload_size,
        expected_item_count=candidate.item_count,
    )

    assert [(item.presentation_kind, item.text) for item in projected] == [
        (ReasoningPresentationKind.SUMMARY, "first summary"),
        (ReasoningPresentationKind.SUMMARY, "second summary"),
        (ReasoningPresentationKind.FULL, "first reasoning"),
        (ReasoningPresentationKind.FULL, "second reasoning"),
    ]
    assert "opaque-carrier" not in repr(projected)


def test_provider_visible_reasoning_rejects_replay_integrity_drift() -> None:
    candidate = _candidate(
        _frozen_object(
            {
                "role": "assistant",
                "content": "public",
                "reasoning": "visible",
            }
        )
    )

    projection = dict(
        codec_kind=candidate.codec_kind,
        payload_bytes=candidate.payload_bytes,
        expected_payload_size=candidate.payload_size,
        expected_item_count=candidate.item_count,
    )
    (block,) = project_provider_visible_reasoning(
        **projection, expected_payload_digest=candidate.payload_digest,
    )
    assert block.text == "visible"
    with pytest.raises(ValueError):
        project_provider_visible_reasoning(
            **projection, expected_payload_digest="sha256:" + "0" * 64,
        )


def test_round5a2_chat_payload_boundary_is_exact() -> None:
    empty = _frozen_object(
        {"role": "assistant", "content": None, "reasoning_content": ""}
    )
    overhead = _candidate(empty).payload_size
    body_size = MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES - overhead
    exact = _frozen_object(
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "x" * body_size,
        }
    )
    assert _candidate(exact).payload_size == MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES
    over = _frozen_object(
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": "x" * (body_size + 1),
        }
    )
    assert len(provider_replay_payload_bytes((over,))) == MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES + 1
    with pytest.raises(ValueError):
        _candidate(over)


def test_chat_fragmented_replay_survives_durable_hydration() -> None:
    # Streaming, commit and later input hydration must agree on the same
    # provider-owned sequence; no former 65K fragment/node count survives.
    details = [{"ordinal": index} for index in range(65_537)]
    item = _frozen_object(
        {"role": "assistant", "content": "done", "reasoning_details": details}
    )
    candidate = _candidate(item)
    manifest = freeze_provider_replay_manifest(
        replay_id=candidate.replay_id,
        assistant_entry_id=candidate.assistant_entry_id,
        wire_api=candidate.wire_api,
        codec_kind=candidate.codec_kind.value,
        provider_replay_contract_fingerprint=candidate.provider_replay_contract_fingerprint,
        replay_target_fingerprint=candidate.replay_target_fingerprint,
        public_projection_fingerprint=candidate.public_projection_fingerprint,
        payload_digest=candidate.payload_digest,
        payload_size=candidate.payload_size,
        item_count=candidate.item_count,
        fragment_fingerprint=candidate.fragment_fingerprint,
    )
    decoded = decode_provider_replay_fragment(
        manifest=manifest, payload_bytes=candidate.payload_bytes
    )
    assert decoded.ordered_items == (item,)
    assert decoded.payload_bytes == candidate.payload_bytes


def test_round5a2_responses_item_count_and_allowlist_are_closed() -> None:
    target = _target(api="openai_responses")
    items = tuple(
        _frozen_object(
            {
                "type": "reasoning",
                "id": f"reasoning:{index}",
                "status": "completed",
                "summary": [],
            }
        )
        for index in range(4_096)
    )
    candidate = build_prepared_durable_provider_assistant_replay(
        session_id='session:336wrfwkamrr3up6kjtsgvgcte',
        workspace_id='workspace:wdl6b3mtrkghwnvjo4an3ekbau',
        assistant_entry_id='entry:yizmduice57hcs52bz2usckgc4',
        target=target,
        public_projection_fingerprint="sha256:" + "2" * 64,
        ordered_items=items,
    )
    assert candidate.item_count == 4_096
    extra = _frozen_object({
        "type": "reasoning", "id": "reasoning:4096", "status": "completed", "summary": [],
    })
    assert _candidate(extra, api="openai_responses").item_count == 1
    with pytest.raises(ValueError):
        build_prepared_durable_provider_assistant_replay(
            session_id='session:336wrfwkamrr3up6kjtsgvgcte',
            workspace_id='workspace:wdl6b3mtrkghwnvjo4an3ekbau',
            assistant_entry_id='entry:yizmduice57hcs52bz2usckgc4',
            target=target,
            public_projection_fingerprint="sha256:" + "2" * 64,
            ordered_items=(*items, extra),
        )
    with pytest.raises(ValueError):
        build_prepared_durable_provider_assistant_replay(
            session_id='session:336wrfwkamrr3up6kjtsgvgcte',
            workspace_id='workspace:wdl6b3mtrkghwnvjo4an3ekbau',
            assistant_entry_id='entry:yizmduice57hcs52bz2usckgc4',
            target=target,
            public_projection_fingerprint="sha256:" + "2" * 64,
            ordered_items=(_frozen_object({"type": "hosted_tool_call"}),),
        )


@pytest.mark.parametrize("model", ["openrouter", "deepseek", "retrieval", "qwen", "kimi"])
def test_model_label_does_not_override_replay_target_matching(model) -> None:
    target, cut, compiled, _ = _visualization_metadata_replay_input(model=model)
    compiled.messages = compiled.messages[:1]
    compiled.message_placements = compiled.message_placements[:1]
    assert select_compatible_provider_replay_manifests(
        manifest_cut=cut, compiled_input=compiled, replay_target=target,
    ) == (cut.manifests, compiled.message_placements)
    for other in (_target(model=model, endpoint="different"), _target(model=model + "-other")):
        assert select_compatible_provider_replay_manifests(
            manifest_cut=cut, compiled_input=compiled, replay_target=other,
        ) == ((), ())
