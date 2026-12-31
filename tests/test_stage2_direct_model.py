"""Direct foreground model-port regression tests."""

from __future__ import annotations
from tests.support.images import bound_test_image
from pulsara_agent.identity import derive_id

import asyncio
import base64
import json
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from pulsara_agent.conversation_kernel.compaction.contracts import (
    provider_input_item_canonical_expanded_bytes,
)
from pulsara_agent.conversation_kernel.direct_model import (
    DirectKernelModelPort,
    KernelModelExecutionRequest,
    KernelModelPreparationRequest,
    KernelModelTargetPreparationRequest,
    quote_provider_followup_wire_resources,
)
from pulsara_agent.conversation_kernel.input_continuity import (
    ProviderInputContinuityConflict,
)
from pulsara_agent.conversation_kernel.provider_dispatch import (
    _semantic_projection_from_compiled,
    prepared_append_candidate,
)
from pulsara_agent.conversation_kernel.cold_epoch import CanonicalColdContinuationSeed
from pulsara_agent.llm.adapters.openai.chat_completions import (
    OpenAIChatCompletionsTransport,
    build_chat_completions_payload,
    chat_semantic_wire_group,
    project_chat_context_bearing_payload_fields,
)
from pulsara_agent.llm.adapters.openai.responses import (
    OpenAIResponsesTransport,
    build_responses_payload,
    project_responses_context_bearing_payload_fields,
    responses_semantic_wire_group,
)
from pulsara_agent.llm.adapters.openai.client import OpenAITransportTimeoutPolicy
from pulsara_agent.llm.input import (
    LLMMessage,
    LLMTextPart,
    LLMToolCall,
    MessageRole,
)
from pulsara_agent.llm.provider_replay import (
    build_prepared_durable_provider_assistant_replay,
)
from pulsara_agent.llm.provider import RouteWireProfile
from pulsara_agent.llm.request import (
    MAXIMUM_PROVIDER_WIRE_INPUT_BYTES,
    provider_assistant_message_public_projection_fingerprint,
)
from pulsara_agent.llm.retry import LLMRetryConfig
from pulsara_agent.llm.normalized_transport import NormalizedProviderTransportExecution
from pulsara_agent.model_input.compiler import StructuredModelInputCompiler
from pulsara_agent.model_input.continuity import (
    InstalledObservationState,
    FULL_HISTORY_CONTEXT_BASE_IDENTITY,
    FrozenProviderInputAppendCompileResult,
    NoNewTriggerAnchor,
    ProcessLocalCanonicalFrontier,
    ProviderInputContinuityScope,
)
from pulsara_agent.model_input.provider_replay import (
    freeze_provider_replay_manifest,
    freeze_provider_replay_manifest_cut,
    freeze_selected_provider_replay_hydration,
    select_compatible_provider_replay_manifests,
)
from pulsara_agent.model_input.contracts import (
    CanonicalInputOriginKind,
    CanonicalModelInputIdentity,
    CanonicalModelInputSnapshot,
    FrozenProviderInputItem,
    FrozenProviderInputItemKind,
    ModelInputScopeKind,
    PreparedProviderInputCut,
    StructuredModelInputCompileRequest,
    canonical_model_input_identity_fingerprint,
    canonical_model_input_snapshot_fingerprint,
)
from pulsara_agent.ports.live_agent_event import (
    TextDeltaPayload,
    TextEndPayload,
    TextStartPayload,
)
from pulsara_agent.ports.provider_stream import (
    ProviderGenerationRetry,
    ProviderModelExecutionFailed,
    ProviderModelOutputIncomplete,
    ProviderOutputIncompleteReason,
    ProviderStreamFailure,
    ProviderStreamTerminal,
)
from pulsara_agent.primitives.model_call import ModelCallPurpose
from pulsara_agent.primitives.context import (
    canonical_json_bytes,
    freeze_json,
    thaw_json,
)
from tests.support.model_config import (
    test_model_binding,
    test_model_limits,
    test_model_runtime,
)
from tests.support.round3 import (
    StructuredToolPort,
    new_test_provider_input_continuity_owner,
    prepare_test_direct_tool_surface,
    prepare_test_model_call,
    static_canonical_compile_facts,
)


def test_round5_foreground_model_rejects_a_total_transport_timeout() -> None:
    runtime = test_model_runtime(
        api_key="sk-fixture-secret",
        base_url="https://example.invalid/v1",
        model_id="test-pro",
        wire_api="openai_chat_completions",
    )
    DirectKernelModelPort(
        model_runtime=runtime, timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, None)
    )
    with pytest.raises(ValueError):
        DirectKernelModelPort(
            model_runtime=runtime, timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, 30)
        )


def test_foreground_target_uses_resolved_model_input_budget_without_implicit_128k_cap() -> (
    None
):
    port = DirectKernelModelPort(
        model_runtime=test_model_runtime(
            api_key="sk-fixture-secret",
            base_url="https://example.invalid/v1",
            model_id="test-pro",
        ),
    )
    prepared = port.prepare_target(
        KernelModelTargetPreparationRequest(
            session_id="session:otdf3zbbht4rja6u3r7fk7ayou",
            turn_id="turn:ex373f542bxd4xoqa6idiev5yq",
            model_call_index=1,
            purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
            maximum_input_tokens=None,
            binding=test_model_binding(port._model_runtime),  # noqa: SLF001
        )
    )

    assert prepared.effective_input_budget_tokens == (
        prepared.target.context_budget.input_budget_tokens
    )
    assert prepared.effective_input_budget_tokens > 128_000


def test_round5_preflight_rejects_a_foreign_transport_timeout_binding() -> None:
    model_runtime = test_model_runtime(
        api_key="sk-fixture-secret",
        base_url="https://example.invalid/v1",
        model_id="test-pro",
        wire_api="openai_chat_completions",
    )
    first = DirectKernelModelPort(
        model_runtime=model_runtime,
        timeout_policy=OpenAITransportTimeoutPolicy(120, 120, 120, 600, None),
    )
    second = DirectKernelModelPort(
        model_runtime=model_runtime,
        timeout_policy=OpenAITransportTimeoutPolicy(120, 120, 120, 601, None),
    )
    request, _tool_port = _prepared_execution(first)
    owner, candidate = _continuity_candidate(request)

    with pytest.raises(ValueError):
        second.preflight_execution(
            request,
            append_candidate=candidate,
            install_authority=owner.install_authority,
        )
    execution = first.preflight_execution(
        request, append_candidate=candidate, install_authority=owner.install_authority
    )
    assert execution.request is request
    request.surface_borrow.close()


class _Round5RetryEndpoint:
    def __init__(self, *, api: str, semantic_output_before_failure: bool) -> None:
        self.api = api
        self.semantic_output_before_failure = semantic_output_before_failure
        self.calls = 0

    async def create(self, **_kwargs: object):
        self.calls += 1
        attempt = self.calls
        if attempt == 1 and not self.semantic_output_before_failure:
            raise ConnectionError("transient connection failure before output")

        async def stream():
            if self.api == "openai_chat_completions":
                yield {
                    "model": "test-pro",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": f"attempt-{attempt}"},
                            "finish_reason": None,
                        }
                    ],
                }
            else:
                yield {
                    "type": "response.output_text.delta",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": f"attempt-{attempt}",
                }
            if attempt == 1:
                raise ConnectionError("transient connection failure after output")
            if self.api == "openai_chat_completions":
                yield {
                    "model": "test-pro",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {},
                            "finish_reason": "stop",
                        }
                    ],
                }
            else:
                yield {
                    "type": "response.completed",
                    "response": {
                        "output": [
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": f"attempt-{attempt}",
                                    }
                                ],
                            }
                        ]
                    },
                }

        return stream()


class _Round5RetryClient:
    def __init__(self, endpoint: _Round5RetryEndpoint) -> None:
        self.chat = SimpleNamespace(completions=endpoint)
        self.responses = endpoint


async def _no_retry_delay(_seconds: float) -> None:
    return


@pytest.mark.parametrize(
    ("api", "transport_type"),
    (
        ("openai_chat_completions", OpenAIChatCompletionsTransport),
        ("openai_responses", OpenAIResponsesTransport),
    ),
)
def test_round5_provider_retries_before_semantic_output(
    api: str,
    transport_type,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    endpoint = _Round5RetryEndpoint(
        api=api,
        semantic_output_before_failure=False,
    )
    transport = transport_type(
        settings=port._model_runtime.settings,  # noqa: SLF001
        timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, None),
        retry_config=LLMRetryConfig(
            attempts=2,
            base_delay_seconds=0.001,
            max_delay_seconds=0.001,
            jitter_ratio=0,
        ),
        retry_sleep=_no_retry_delay,
        _client=_Round5RetryClient(endpoint),
    )

    async def collect() -> list[object]:
        return [
            item
            async for item in transport.stream(
                call=request.prepared_call.call,
                context=execution.final_context,
            )
        ]

    items = asyncio.run(collect())
    assert endpoint.calls == 2
    assert any(isinstance(item, TextDeltaPayload) for item in items)
    assert not any(isinstance(item, ProviderStreamFailure) for item in items)
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "transport_type"),
    (
        ("openai_chat_completions", OpenAIChatCompletionsTransport),
        ("openai_responses", OpenAIResponsesTransport),
    ),
)
def test_agent_provider_replaces_partial_generation_before_acceptance(
    api: str,
    transport_type,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    endpoint = _Round5RetryEndpoint(
        api=api,
        semantic_output_before_failure=True,
    )
    transport = transport_type(
        settings=port._model_runtime.settings,  # noqa: SLF001
        timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, None),
        retry_config=LLMRetryConfig(
            attempts=2,
            base_delay_seconds=0.001,
            max_delay_seconds=0.001,
            jitter_ratio=0,
        ),
        retry_sleep=_no_retry_delay,
        _client=_Round5RetryClient(endpoint),
    )

    async def collect() -> list[object]:
        return [
            item
            async for item in transport.stream(
                call=request.prepared_call.call,
                context=execution.final_context,
            )
        ]

    items = asyncio.run(collect())
    assert endpoint.calls == 2
    replacement = next(index for index, item in enumerate(items) if isinstance(item, ProviderGenerationRetry))
    assert "".join(item.delta for item in items[:replacement] if isinstance(item, TextDeltaPayload)) == "attempt-1"
    assert "".join(item.delta for item in items[replacement + 1:] if isinstance(item, TextDeltaPayload)) == "attempt-2"
    assert not any(isinstance(item, ProviderStreamFailure) for item in items)
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "transport_type", "failure_kind"),
    (
        ("openai_chat_completions", OpenAIChatCompletionsTransport, "exception"),
        ("openai_responses", OpenAIResponsesTransport, "exception"),
        ("openai_responses", OpenAIResponsesTransport, "stream"),
        ("openai_chat_completions", OpenAIChatCompletionsTransport, "close"),
        ("openai_responses", OpenAIResponsesTransport, "close"),
    ),
)
def test_provider_error_details_preserve_cause_without_exact_credential(
    api: str,
    transport_type,
    failure_kind: str,
    monkeypatch,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    prepared = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    secret = "sk-fixture-secret"
    message = f"Upstream rejected credential {secret}; request req-safe-123."
    closed = False

    async def create(**_kwargs):
        if failure_kind == "exception":
            raise RuntimeError(message)

        async def stream():
            if failure_kind == "stream":
                yield {
                    "type": "response.failed",
                    "response": {
                        "error": {"message": message},
                    },
                }

        return stream()

    async def close():
        nonlocal closed
        closed = True
        if failure_kind == "close":
            raise RuntimeError(message)

    def build_client(**kwargs):
        assert kwargs["api_key"] == secret
        endpoint = SimpleNamespace(create=create)
        return SimpleNamespace(
            chat=SimpleNamespace(completions=endpoint),
            responses=endpoint,
            close=close,
        )

    # Exercise the saved-credential path; injecting _client bypasses that owner.
    monkeypatch.setattr(
        f"{transport_type.__module__}.build_async_openai_client",
        build_client,
    )
    transport = transport_type(
        settings=port._model_runtime.settings,  # noqa: SLF001
        timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, None),
        retry_config=LLMRetryConfig(enabled=False),
    )

    async def collect():
        execution = NormalizedProviderTransportExecution(
            transport.stream(
                call=request.prepared_call.call,
                context=prepared.final_context,
            )
        )
        try:
            while (item := await execution.read_next()) is not None:
                if isinstance(item, ProviderStreamTerminal):
                    assert item.error is not None
                    return str(ProviderModelExecutionFailed(item.error))
        finally:
            await execution.aclose()
        pytest.fail("expected a provider failure")

    try:
        detail = asyncio.run(collect())
        scrub = port._model_runtime.settings.read().credential_scrub_set()
        assert secret not in detail
        assert scrub.scrub_text(message) in detail
        assert closed
    finally:
        request.surface_borrow.close()


def _prepared_execution(
    port: DirectKernelModelPort,
    *,
    maximum_input_tokens: int = 4_096,
    tool_names: tuple[str, ...] = ("read_file",),
    scope_kind: ModelInputScopeKind = ModelInputScopeKind.ROOT,
    canonical_items: tuple[FrozenProviderInputItem, ...] = (),
    session_id: str = "session:336wrfwkamrr3up6kjtsgvgcte",
    turn_id: str = "turn:klmmazz67vfgsfsvg6ceqgdsfu",
) -> tuple[KernelModelExecutionRequest, StructuredToolPort]:
    revision_id = "binding:2vbfj7ycdmvjuwmj3feeoqytyi"
    sequence = max(
        (item.source_entry_sequence or 0 for item in canonical_items), default=0
    )
    tool_port = StructuredToolPort(object(), tool_names=tool_names)
    binding = test_model_binding(port._model_runtime)  # noqa: SLF001
    surface = prepare_test_direct_tool_surface(
        tool_port,
        conversation_scope_kind=scope_kind,
        wire_api=port._model_runtime.connection(binding).target.wire_api.value,  # noqa: SLF001
    )
    prepared = prepare_test_model_call(
        port,
        KernelModelPreparationRequest(
            session_id=session_id,
            turn_id=turn_id,
            model_call_index=1,
            purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
            maximum_input_tokens=maximum_input_tokens,
            binding=binding,
            tool_surface=surface,
        ),
    )
    identity = CanonicalModelInputIdentity(
        session_id=session_id,
        turn_id=turn_id,
        initial_entry_id="entry:x6eevt4jzgsks3d5pdcognxexm",
        context_binding_revision_id=revision_id,
        provider_input_through_sequence=sequence,
        conversation_scope_kind=scope_kind,
        identity_fingerprint=canonical_model_input_identity_fingerprint(
            session_id=session_id,
            turn_id=turn_id,
            initial_entry_id="entry:x6eevt4jzgsks3d5pdcognxexm",
            context_binding_revision_id=revision_id,
            provider_input_through_sequence=sequence,
            conversation_scope_kind=scope_kind,
        ),
    )
    canonical_expanded_bytes = sum(
        provider_input_item_canonical_expanded_bytes(item) for item in canonical_items
    )
    snapshot = CanonicalModelInputSnapshot(
        identity=identity,
        items=canonical_items,
        canonical_expanded_bytes=canonical_expanded_bytes,
        snapshot_fingerprint=canonical_model_input_snapshot_fingerprint(
            identity=identity,
            items=canonical_items,
            canonical_expanded_bytes=canonical_expanded_bytes,
            closures=(),
            late_outcomes=(),
        ),
    )
    canonical_facts = static_canonical_compile_facts(snapshot)
    from tests.support.model_input import _sources, _candidate
    from pulsara_agent.model_input.contracts import ContextSourceKind
    sources = _sources(_candidate(ContextSourceKind.BASE_SYSTEM,"ROOT SYSTEM"))
    compiled = StructuredModelInputCompiler().compile(
        StructuredModelInputCompileRequest(
            context_id="context:maoywbssk6zspli7b2bnu3pala",
            model_call_index=1,
            canonical_input=snapshot,
            canonical_facts=canonical_facts,
            compile_binding=prepared.compile_binding,
            sources=sources,
        )
    )
    wire_input_plan = port.plan_wire_input(
        prepared_call=prepared,
        compiled_input=compiled,
        predecessor_view=None,
    )
    borrow = tool_port.borrow_tool_surface(surface)
    return (
        KernelModelExecutionRequest(
            session_id=session_id,
            turn_id=turn_id,
            model_call_index=1,
            prepared_call=prepared,
            compiled_input=compiled,
            wire_input_plan=wire_input_plan,
            cut=PreparedProviderInputCut(
                session_id=session_id,
                turn_id=turn_id,
                context_binding_revision_id=revision_id,
                provider_input_through_sequence=sequence,
            ),
            surface_borrow=borrow,
        ),
        tool_port,
    )


def _port(
    *,
    usage_observer=None,
    api: str = "openai_chat_completions",
    route_wire_profile: RouteWireProfile | None = None,
    tool_call: bool | None = True,
) -> DirectKernelModelPort:
    return DirectKernelModelPort(
        model_runtime=test_model_runtime(
            api_key="sk-fixture-secret",
            base_url="https://example.invalid/v1",
            model_id="test-pro",
            wire_api=api,
            route_wire_profile=route_wire_profile,
            tool_call=tool_call,
        ),
        usage_observer=usage_observer,
    )


async def _collect_preflighted(
    port: DirectKernelModelPort, request: KernelModelExecutionRequest
) -> list[object]:
    owner, append_candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=append_candidate,
        install_authority=owner.install_authority,
    )
    permit = owner.install(
        candidate=append_candidate,
        execution=execution,
    )
    return [item async for item in execution.open_once(permit)]


def _continuity_candidate(request: KernelModelExecutionRequest, owner=None):
    identity = request.compiled_input.canonical_input_identity
    scope = ProviderInputContinuityScope(
        session_id=request.session_id,
        scope_kind=identity.conversation_scope_kind,
    )
    owner = owner or new_test_provider_input_continuity_owner(request.session_id,
        session_kind=identity.conversation_scope_kind)
    frontier = ProcessLocalCanonicalFrontier(
        latest_context_binding_revision_id=identity.context_binding_revision_id,
        context_base_semantic_identity=FULL_HISTORY_CONTEXT_BASE_IDENTITY,
        through_sequence=identity.provider_input_through_sequence,
        ordered_item_fingerprints=(),
    )
    planning = owner.freeze_planning_input(
        scope=scope,
        canonical_frontier=frontier,
        dispatch_anchor=NoNewTriggerAnchor(None),
    )
    tool_exposure_plan = request.prepared_call.tool_surface.capability_exposure_plan
    assert tool_exposure_plan is not None
    preparation_basis = SimpleNamespace(
        call_target=request.prepared_call.epoch_call_target,
        canonical_read=SimpleNamespace(),
        capability_dispatch_cut=SimpleNamespace(),
    )
    transition = owner.issue_transition(
        planning=planning,
        preparation_basis=preparation_basis,
        call_target=request.prepared_call.epoch_call_target,
        seed=CanonicalColdContinuationSeed(dispatch_read=SimpleNamespace()),
        semantic_projection=_semantic_projection_from_compiled(request.compiled_input),
        wire_input_plan=request.wire_input_plan,
    )
    candidate = prepared_append_candidate(
        planning=planning,
        transition=transition,
        call_target=request.prepared_call.epoch_call_target,
        compiled_result=FrozenProviderInputAppendCompileResult(
            compiled_input=request.compiled_input,
            canonical_frontier=frontier,
            observation_state=InstalledObservationState(),
            appended_message_count=len(request.compiled_input.messages),
        ),
        wire_input_plan=request.wire_input_plan,
        tool_exposure_plan=tool_exposure_plan,
        preparation_basis=preparation_basis,
    )
    owner.register(candidate)
    return owner, candidate


def test_stage2_direct_model_freezes_output_budget_system_and_tools() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    prepared = request.prepared_call
    compiled = request.compiled_input

    assert prepared.compile_binding.effective_output_tokens == (
        prepared.call.target.limits.max_output_tokens
    )
    assert compiled.system_prompt.startswith("ROOT SYSTEM")
    assert [item.name for item in compiled.tools] == ["read_file"]
    assert (
        request.wire_input_plan.quote.budget_input_tokens
        <= prepared.compile_binding.effective_input_budget_tokens
    )
    assert not hasattr(compiled, "final_estimate")
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "builder", "output_key"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            "max_completion_tokens",
        ),
        ("openai_responses", build_responses_payload, "max_output_tokens"),
    ),
)
@pytest.mark.parametrize("output_limit", (128_000, 384_000, 1_050_000))
@pytest.mark.parametrize(
    "scope_kind", (ModelInputScopeKind.ROOT, ModelInputScopeKind.SUBAGENT)
)
def test_foreground_large_provider_output_survives_compilation_and_preflight(
    api,
    builder,
    output_key,
    output_limit,
    scope_kind,
) -> None:
    # The provider limit must survive the whole foreground path (not just
    # payload construction); ROOT and SUBAGENT use the same budget owner.
    runtime = test_model_runtime(
        wire_api=api,
        limits=test_model_limits(
            total_context_tokens=1_050_000,
            max_input_tokens=922_000,
            max_output_tokens=output_limit,
            default_output_tokens=output_limit,
        ),
    )
    port = DirectKernelModelPort(model_runtime=runtime)
    request, _ = _prepared_execution(
        port,
        scope_kind=scope_kind,
    )
    try:
        owner, candidate = _continuity_candidate(request)
        execution = port.preflight_execution(
            request,
            append_candidate=candidate,
            install_authority=owner.install_authority,
        )
        prepared = request.prepared_call
        assert prepared.compile_binding.effective_output_tokens == output_limit
        frozen = prepared.epoch_call_target.physical_call_target.input_budget
        assert frozen.maximum_output_tokens == output_limit
        assert frozen.effective_output_tokens == output_limit
        assert prepared.call.target.context_budget.input_budget_tokens == (
            922_000 - 8_192
        )
        payload = builder(call=prepared.call, context=execution.final_context)
        wire_input = request.wire_input_plan.quote.raw_final_wire_estimated_input_tokens
        assert payload[output_key] == min(output_limit, 1_050_000 - wire_input - 8_192)
        assert payload[output_key] > 16_384
        assert wire_input + payload[output_key] + 8_192 <= 1_050_000
        assert request.compiled_input.system_prompt.startswith("ROOT SYSTEM")
        assert [item.name for item in request.compiled_input.tools] == ["read_file"]
    finally:
        request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder"),
    (
        ("openai_chat_completions", build_chat_completions_payload),
        ("openai_responses", build_responses_payload),
    ),
)
def test_round5b_adapter_encodes_explicit_summary_tool_choice_auto(
    api,
    payload_builder,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )

    ordinary_payload = payload_builder(
        call=request.prepared_call.call,
        context=execution.final_context,
    )
    summary_plan = port.freeze_wire_measurement(
        call=request.prepared_call.call,
        compile_binding=request.prepared_call.compile_binding,
        native_projection_set=request.prepared_call.native_projection_set,
        semantic_input=request.compiled_input,
        replay_hydration=None,
        tool_choice="auto",
    ).prepare_executable_plan()
    summary_payload = payload_builder(
        call=request.prepared_call.call,
        context=replace(
            execution.final_context,
            provider_wire_input_plan=summary_plan,
            tool_choice="auto",
        ),
    )

    assert "tool_choice" not in ordinary_payload
    assert summary_payload["tool_choice"] == "auto"
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder", "payload_projection"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            project_chat_context_bearing_payload_fields,
        ),
        (
            "openai_responses",
            build_responses_payload,
            project_responses_context_bearing_payload_fields,
        ),
    ),
)
def test_final_wire_measurement_is_the_exact_adapter_payload_projection(
    api,
    payload_builder,
    payload_projection,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    prepared = request.prepared_call
    measurement = port.freeze_wire_measurement(
        call=prepared.call,
        compile_binding=prepared.compile_binding,
        native_projection_set=prepared.native_projection_set,
        semantic_input=request.compiled_input,
        replay_hydration=None,
    )
    quote = measurement.quote

    assert quote == request.wire_input_plan.quote
    assert quote.replaced_generic_wire_estimated_tokens == 0
    assert quote.replay_wire_estimated_tokens == 0
    assert (
        quote.raw_final_wire_estimated_input_tokens
        == quote.generic_wire_estimated_input_tokens
    )
    plan = measurement.prepare_executable_plan()
    projection = thaw_json(plan.materialization.context_bearing_projection)
    assert isinstance(projection, dict)
    assert quote.final_wire_utf8_bytes == len(canonical_json_bytes(projection))

    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    payload = payload_builder(
        call=prepared.call,
        context=replace(execution.final_context, provider_wire_input_plan=plan),
    )
    assert payload_projection(payload) == projection
    with pytest.raises(RuntimeError):
        measurement.discard_materialization_to_quote()
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder", "payload_projection", "input_key", "image_type"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            project_chat_context_bearing_payload_fields,
            "messages",
            "image_url",
        ),
        (
            "openai_responses",
            build_responses_payload,
            project_responses_context_bearing_payload_fields,
            "input",
            "input_image",
        ),
    ),
)
def test_k3_typed_image_compiles_once_into_the_exact_final_payload(
    api,
    payload_builder,
    payload_projection,
    input_key: str,
    image_type: str,
) -> None:
    output = BytesIO()
    Image.new("RGB", (7, 5), (11, 23, 41)).save(output, "PNG")
    image = bound_test_image("image/png", output.getvalue(), 7, 5)
    item = FrozenProviderInputItem(
        item_kind=FrozenProviderInputItemKind.USER,
        source_entry_id="entry:x6eevt4jzgsks3d5pdcognxexm",
        source_entry_sequence=1,
        source_turn_id="turn:klmmazz67vfgsfsvg6ceqgdsfu",
        content=(LLMTextPart("before"), image, LLMTextPart("after"), image),
        input_origin=CanonicalInputOriginKind.HUMAN_MESSAGE,
    )
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port, canonical_items=(item,))
    plan = request.wire_input_plan
    projection = thaw_json(plan.materialization.context_bearing_projection)
    assert isinstance(projection, dict)

    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    payload = payload_builder(
        call=request.prepared_call.call,
        context=execution.final_context,
    )

    assert payload_projection(payload) == projection
    wire_items = projection[input_key]
    assert isinstance(wire_items, list)
    image_wire_items = [
        wire_item
        for wire_item in wire_items
        if isinstance(wire_item, dict)
        and isinstance(wire_item.get("content"), list)
        and any(
            part.get("type") == image_type
            for part in wire_item["content"]
            if isinstance(part, dict)
        )
    ]
    assert len(image_wire_items) == 1
    content = image_wire_items[0]["content"]
    text_type = "text" if api == "openai_chat_completions" else "input_text"
    assert [part["type"] for part in content] == [
        text_type,
        text_type,
        image_type,
        text_type,
        text_type,
        image_type,
    ]
    text_parts = [part["text"] for part in content if part["type"] == text_type]
    assert text_parts[0] == "before" and text_parts[2] == "after"
    assert text_parts[1] == text_parts[3]
    assert json.loads(text_parts[1])["pulsara_image"]["target"] == {
        "kind": "IMAGE_REF", "image_ref": image.image_ref,
    }
    expected_url = "data:image/png;base64," + base64.b64encode(
        image.immutable_bytes
    ).decode("ascii")
    if api == "openai_chat_completions":
        actual_urls = [
            part["image_url"]["url"] for part in content if part["type"] == image_type
        ]
    else:
        actual_urls = [
            part["image_url"] for part in content if part["type"] == image_type
        ]
    assert actual_urls == [expected_url, expected_url]
    assert plan.quote.final_wire_visual_image_tokens == 512
    assert plan.quote.final_wire_utf8_bytes == len(canonical_json_bytes(projection))
    request.surface_borrow.close()


@pytest.mark.parametrize("api", ("openai_chat_completions", "openai_responses"))
def test_k3_followup_quote_uses_the_exact_installed_wire_owner(api: str) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    assistant = LLMMessage.assistant_turn(
        text="answer",
        tool_calls=(
            LLMToolCall(id="call:1", name="read_file", arguments='{"path":"x"}'),
        ),
    )
    result = LLMMessage.tool_result("result", tool_call_id="call:1")

    quote = quote_provider_followup_wire_resources(
        plan=request.wire_input_plan, call=request.prepared_call.call,
        actual_assistant_message=assistant,
        provider_replay=None,
        bounded_suffix_messages=(result,),
    )

    appended = (
        (*chat_semantic_wire_group(assistant),)
        if api == "openai_chat_completions"
        else (*responses_semantic_wire_group(assistant),)
    )
    appended += (
        (*chat_semantic_wire_group(result),)
        if api == "openai_chat_completions"
        else (*responses_semantic_wire_group(result),)
    )
    projection = thaw_json(
        request.wire_input_plan.materialization.context_bearing_projection
    )
    assert isinstance(projection, dict)
    key = "messages" if api == "openai_chat_completions" else "input"
    existing = projection[key]
    assert isinstance(existing, list)
    projection[key] = [*existing, *appended]
    assert quote.final_wire_utf8_bytes == len(canonical_json_bytes(projection))
    suffix = request.prepared_call.call.target.token_estimator.estimate_ordered_wire_json_components(
        ordered_input_items=appended,
        ordered_input_sources=tuple(
            message
            for message, group in (
                (assistant, appended[: len(appended) - 1]),
                (result, appended[len(appended) - 1 :]),
            )
            for _ in group
        ),
    )
    assert quote.raw_final_wire_estimated_input_tokens == (
        request.wire_input_plan.quote.raw_final_wire_estimated_input_tokens
        + suffix.total_input_tokens
    )
    assert quote.appended_wire_item_count == len(appended)
    request.surface_borrow.close()


@pytest.mark.parametrize("api", ("openai_chat_completions", "openai_responses"))
def test_k3_followup_quote_counts_image_dimensions_and_elides_payload_tokens(
    api: str,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    assistant = LLMMessage.assistant_turn(
        tool_calls=(
            LLMToolCall(id="call:image", name="view_image", arguments='{"path":"x"}'),
        ),
    )
    result = LLMMessage.tool_result(
        '{"path":"x","status":"image_attached"}', tool_call_id="call:image"
    )

    def quoted(payload: bytes, *, width: int, height: int):
        carrier = LLMMessage(
            role=MessageRole.USER,
            content=(
                LLMTextPart("source"),
                bound_test_image("image/png", payload, width, height),
            ),
        )
        return quote_provider_followup_wire_resources(
            plan=request.wire_input_plan, call=request.prepared_call.call,
            actual_assistant_message=assistant,
            provider_replay=None,
            bounded_suffix_messages=(result, carrier),
        )

    low_small = quoted(b"x", width=1, height=1)
    low_large_payload = quoted(b"x" * 500_000, width=1, height=1)
    high_small_payload = quoted(b"x", width=4096, height=4096)

    assert low_small.raw_final_wire_estimated_input_tokens == (
        low_large_payload.raw_final_wire_estimated_input_tokens
    )
    assert low_large_payload.final_wire_utf8_bytes > low_small.final_wire_utf8_bytes
    assert high_small_payload.raw_final_wire_estimated_input_tokens > (
        low_large_payload.raw_final_wire_estimated_input_tokens
    )
    request.surface_borrow.close()


def test_k3_followup_quote_uses_native_replay_in_place_of_generic_assistant() -> None:
    port = _port(api="openai_chat_completions")
    request, _tool_port = _prepared_execution(port)
    assistant = LLMMessage.assistant_turn(text="public")
    native_item = freeze_json(
        {
            "role": "assistant",
            "content": "public",
            "reasoning_content": "opaque",
        }
    )
    assert not isinstance(native_item, tuple)
    replay = build_prepared_durable_provider_assistant_replay(
        session_id=request.session_id,
        workspace_id="workspace:wdl6b3mtrkghwnvjo4an3ekbau",
        assistant_entry_id="entry:5qidalqvkujk5ykzzzfpwie2qy",
        target=port.replay_target_for_resolved_call(request.prepared_call.call),
        public_projection_fingerprint="sha256:" + "1" * 64,
        ordered_items=(native_item,),
    )

    quote = quote_provider_followup_wire_resources(
        plan=request.wire_input_plan, call=request.prepared_call.call,
        actual_assistant_message=assistant,
        provider_replay=replay,
        bounded_suffix_messages=(),
    )

    projection = thaw_json(
        request.wire_input_plan.materialization.context_bearing_projection
    )
    assert isinstance(projection, dict)
    messages = projection["messages"]
    assert isinstance(messages, list)
    projection["messages"] = [*messages, thaw_json(native_item)]
    assert quote.final_wire_utf8_bytes == len(canonical_json_bytes(projection))
    assert quote.appended_wire_item_count == 1
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder", "payload_projection"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            project_chat_context_bearing_payload_fields,
        ),
        (
            "openai_responses",
            build_responses_payload,
            project_responses_context_bearing_payload_fields,
        ),
    ),
)
def test_final_wire_projection_measures_sdk_merged_extra_body(
    api,
    payload_builder,
    payload_projection,
) -> None:
    vendor_context = {"fixture": "preserved"}
    port = _port(
        api=api,
        route_wire_profile=RouteWireProfile(
            id="test:extra-body",
            wire_api=api,
            request_extra_body={"vendor_context": vendor_context},
        ),
    )
    request, _tool_port = _prepared_execution(port)
    plan = request.wire_input_plan
    projection = thaw_json(plan.materialization.context_bearing_projection)
    assert isinstance(projection, dict)
    assert projection["vendor_context"] == vendor_context
    assert "extra_body" not in projection
    assert plan.quote.final_wire_utf8_bytes == len(canonical_json_bytes(projection))

    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    payload = payload_builder(
        call=request.prepared_call.call,
        context=execution.final_context,
    )
    assert payload["extra_body"] == {"vendor_context": vendor_context}
    assert "vendor_context" not in payload
    assert payload_projection(payload) == projection
    request.surface_borrow.close()


@pytest.mark.parametrize("api", ("openai_chat_completions", "openai_responses"))
def test_final_wire_quote_is_one_shot_without_creating_an_executable_plan(
    api: str,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    prepared = request.prepared_call
    measurement = port.freeze_wire_measurement(
        call=prepared.call,
        compile_binding=prepared.compile_binding,
        native_projection_set=prepared.native_projection_set,
        semantic_input=request.compiled_input,
        replay_hydration=None,
    )

    assert measurement.discard_materialization_to_quote() == (
        request.wire_input_plan.quote
    )
    with pytest.raises(RuntimeError):
        measurement.prepare_executable_plan()
    request.surface_borrow.close()


@pytest.mark.parametrize("api", ("openai_chat_completions", "openai_responses"))
def test_native_replay_preserves_inline_visualization_marker(
    api: str,
) -> None:
    assistant_entry_id = "entry:blzvcxjwbvctrcbukdihh2ftim"
    marker_text = "answer\n\n```pulsara-viz\nchart.html\n```"
    assistant = FrozenProviderInputItem(
        item_kind=FrozenProviderInputItemKind.ASSISTANT,
        source_entry_id=assistant_entry_id,
        source_entry_sequence=1,
        source_turn_id="turn:6jm3rew3jceuvfhjqj2bpxvkhy",
        content=(LLMTextPart(marker_text),),
    )
    next_user = FrozenProviderInputItem(
        item_kind=FrozenProviderInputItemKind.USER,
        source_entry_id="entry:x6eevt4jzgsks3d5pdcognxexm",
        source_entry_sequence=2,
        source_turn_id="turn:klmmazz67vfgsfsvg6ceqgdsfu",
        content=(LLMTextPart("continue"),),
        input_origin=CanonicalInputOriginKind.HUMAN_MESSAGE,
    )
    port = _port(api=api)
    request, _tool_port = _prepared_execution(
        port,
        canonical_items=(assistant, next_user),
    )
    try:
        compiled = request.compiled_input
        owner_indexes = [
            index
            for index, placement in enumerate(compiled.message_placements)
            if placement.origin_entry_id == assistant_entry_id
        ]
        assert len(owner_indexes) == 1
        assert [compiled.messages[index].role for index in owner_indexes] == [
            MessageRole.ASSISTANT,
        ]
        assistant_index = owner_indexes[0]
        target = port.replay_target(request.prepared_call)
        native_item = (
            {
                "role": "assistant",
                "content": marker_text,
                "reasoning_content": "thought",
            }
            if api == "openai_chat_completions"
            else {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": marker_text}],
            }
        )
        frozen_native_item = freeze_json(native_item)
        candidate = build_prepared_durable_provider_assistant_replay(
            session_id="session:336wrfwkamrr3up6kjtsgvgcte",
            workspace_id="workspace:wdl6b3mtrkghwnvjo4an3ekbau",
            assistant_entry_id=assistant_entry_id,
            target=target,
            public_projection_fingerprint=(
                provider_assistant_message_public_projection_fingerprint(
                    compiled.messages[assistant_index]
                )
            ),
            ordered_items=(frozen_native_item,),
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
        identity = compiled.canonical_input_identity
        manifest_cut = freeze_provider_replay_manifest_cut(
            session_id=identity.session_id,
            scope=ProviderInputContinuityScope(
                session_id=identity.session_id,
                scope_kind=identity.conversation_scope_kind,
            ),
            context_binding_revision_id=identity.context_binding_revision_id,
            provider_input_through_sequence=identity.provider_input_through_sequence,
            manifests=(manifest,),
        )
        selected, placements = select_compatible_provider_replay_manifests(
            manifest_cut=manifest_cut,
            compiled_input=compiled,
            replay_target=target,
        )
        hydration = freeze_selected_provider_replay_hydration(
            manifest_cut=manifest_cut,
            compiled_input=compiled,
            replay_target=target,
            selected_manifests=selected,
            selected_placements=placements,
            fragments=(candidate.fragment(),),
        )
        plan = port.plan_wire_input(
            prepared_call=request.prepared_call,
            compiled_input=compiled,
            predecessor_view=None,
            replay_hydration=hydration,
        )
        wire_items = tuple(
            thaw_json(item) for item in plan.materialization.ordered_input_items
        )
        native_index = wire_items.index(native_item)
        assert len(plan.replacements) == 1
        assert plan.replacements[0].message_count == 1
        assert plan.replacements[0].first_message_ordinal == assistant_index
        assert wire_items[native_index] == native_item
        assert any(item.get("role") == "user" and item.get("content") == "continue"
                   for item in wire_items[native_index + 1 :])
    finally:
        request.surface_borrow.close()


def test_final_wire_quote_can_cross_hard_bounds_but_plan_cannot() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    plan = request.wire_input_plan
    quote = plan.quote
    assert quote.raw_final_wire_estimated_input_tokens > 0

    token_overbound = replace(
        quote,
        effective_input_budget_tokens=quote.raw_final_wire_estimated_input_tokens - 1,
    )
    byte_overbound = replace(
        quote,
        final_wire_utf8_bytes=MAXIMUM_PROVIDER_WIRE_INPUT_BYTES + 1,
    )
    assert token_overbound.raw_final_wire_estimated_input_tokens > (
        token_overbound.effective_input_budget_tokens
    )
    assert byte_overbound.final_wire_utf8_bytes > MAXIMUM_PROVIDER_WIRE_INPUT_BYTES
    assert token_overbound.budget_input_tokens > token_overbound.effective_input_budget_tokens
    at_limit = replace(quote, effective_input_budget_tokens=quote.budget_input_tokens)
    assert replace(plan, quote=at_limit).quote == at_limit
    with pytest.raises(ValueError):
        replace(plan, quote=token_overbound)
    with pytest.raises(ValueError):
        replace(plan, quote=byte_overbound)
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder", "message_key", "system_key"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            "messages",
            None,
        ),
        ("openai_responses", build_responses_payload, "input", "instructions"),
    ),
)
def test_round3_1_adapter_wire_items_preserve_strict_prefix_and_steer_order(
    api,
    payload_builder,
    message_key: str,
    system_key: str | None,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    first_context = execution.final_context
    first_payload = payload_builder(
        call=request.prepared_call.call, context=first_context
    )

    steer_messages = tuple(
        LLMMessage.user(value) for value in ("steer one", "steer two", "steer three")
    )
    second_context = replace(
        first_context,
        messages=first_context.messages + steer_messages,
        context_id="context:ztxjvul5qblmfspej6wxozekxi",
        model_call_index=2,
        provider_wire_input_plan=None,
    )
    second_payload = payload_builder(
        call=request.prepared_call.call, context=second_context
    )
    before = first_payload[message_key]
    after = second_payload[message_key]
    assert after[: len(before)] == before
    assert len(after) == len(before) + 3
    assert [item["role"] for item in after[-3:]] == ["user", "user", "user"]
    if api == "openai_chat_completions":
        assert [item["content"] for item in after[-3:]] == [
            "steer one",
            "steer two",
            "steer three",
        ]
    else:
        assert first_payload["store"] is False
        assert "previous_response_id" not in first_payload
        assert [item["content"] for item in after[-3:]] == [
            "steer one",
            "steer two",
            "steer three",
        ]
    assert first_payload.get("tools") == second_payload.get("tools")
    if system_key is None:
        assert first_payload["messages"][0] == second_payload["messages"][0]
    else:
        assert first_payload[system_key] == second_payload[system_key]
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "payload_builder", "message_key", "system_key"),
    (
        (
            "openai_chat_completions",
            build_chat_completions_payload,
            "messages",
            None,
        ),
        ("openai_responses", build_responses_payload, "input", "instructions"),
    ),
)
def test_round3_1_adapter_preserves_twelve_call_strict_prefix_trajectory(
    api,
    payload_builder,
    message_key: str,
    system_key: str | None,
) -> None:
    port = _port(api=api)
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    contexts = [execution.final_context]
    for call_index in range(2, 13):
        previous = contexts[-1]
        if call_index % 3 == 0:
            tool_call_id = f"tool-call:{call_index}"
            suffix = (
                LLMMessage.assistant_turn(
                    text=f"using tool {call_index}",
                    tool_calls=(
                        LLMToolCall(
                            id=tool_call_id,
                            name="read_file",
                            arguments='{"path":"README.md"}',
                        ),
                    ),
                ),
                LLMMessage.tool_result(
                    f"tool result {call_index}", tool_call_id=tool_call_id
                ),
            )
        elif call_index % 3 == 1:
            suffix = (LLMMessage.user(f"steer {call_index}"),)
        else:
            suffix = (LLMMessage.assistant(f"answer {call_index}"),)
        contexts.append(
            replace(
                previous,
                messages=previous.messages + suffix,
                context_id=derive_id(
                    "context", "test-fixture", f"context:trajectory:{call_index}"
                ),
                model_call_index=call_index,
            )
        )

    payloads = [
        payload_builder(call=request.prepared_call.call, context=context)
        for context in contexts
    ]
    for previous, current in zip(payloads[:-1], payloads[1:], strict=True):
        old_items = previous[message_key]
        new_items = current[message_key]
        assert new_items[: len(old_items)] == old_items
        assert previous.get("tools") == current.get("tools")
        if system_key is None:
            assert previous["messages"][0] == current["messages"][0]
        else:
            assert previous[system_key] == current[system_key]
    request.surface_borrow.close()


def test_stage2_direct_model_rejects_invalid_compiled_input_before_send() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    other, _other_tool_port = _prepared_execution(port)
    assert request.compiled_input.canonical_input_identity == other.compiled_input.canonical_input_identity
    assert request.wire_input_plan.compiled_semantic_fingerprint != other.compiled_input.compiled_semantic_fingerprint
    with pytest.raises(ValueError):
        replace(request, compiled_input=other.compiled_input)
    request.surface_borrow.close()
    other.surface_borrow.close()


def test_round3_execution_exactly_joins_provider_cut_before_open() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    assert replace(request, cut=replace(request.cut)) == request
    with pytest.raises(ValueError):
        replace(
            request,
            cut=replace(
                request.cut,
                context_binding_revision_id="binding:q6ok2vol7zofof5kqdikkvooee",
                provider_input_through_sequence=1,
            ),
        )
    request.surface_borrow.close()


def test_round3_1_open_rejects_forged_same_shape_install_permit() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    execution = port.preflight_execution(
        request,
        append_candidate=candidate,
        install_authority=owner.install_authority,
    )
    permit = owner.install(
        candidate=candidate,
        execution=execution,
    )
    forged = replace(permit)

    async def collect() -> list[object]:
        return [item async for item in execution.open_once(forged)]

    assert forged == permit and forged is not permit
    with pytest.raises(ProviderInputContinuityConflict):
        asyncio.run(collect())
    owner.install_authority.consume(permit, candidate=candidate, execution=execution)
    with pytest.raises(ProviderInputContinuityConflict):
        owner.install_authority.consume(permit, candidate=candidate, execution=execution)
    request.surface_borrow.close()


def test_round5a1_preflight_rejects_same_shape_unregistered_wire_plan() -> None:
    port = _port()
    request, _tool_port = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    forged_request = replace(
        request,
        wire_input_plan=replace(request.wire_input_plan),
    )

    assert forged_request.wire_input_plan == request.wire_input_plan
    assert forged_request.wire_input_plan is not request.wire_input_plan
    with pytest.raises(ProviderInputContinuityConflict):
        port.preflight_execution(
            forged_request,
            append_candidate=candidate,
            install_authority=owner.install_authority,
        )
    execution = port.preflight_execution(
        request, append_candidate=candidate, install_authority=owner.install_authority
    )
    assert execution.request is request

    request.surface_borrow.close()


def test_round3_execution_rejects_other_subagent_surface_access() -> None:
    port = _port()
    request_a, _tool_port_a = _prepared_execution(
        port,
        scope_kind=ModelInputScopeKind.SUBAGENT,
    )
    request_b, _tool_port_b = _prepared_execution(
        port,
        scope_kind=ModelInputScopeKind.SUBAGENT,
    )
    assert request_b.cut == request_a.cut
    assert request_b.prepared_call.tool_surface != request_a.prepared_call.tool_surface
    with pytest.raises(ValueError):
        replace(
            request_b,
            compiled_input=request_a.compiled_input,
            cut=request_a.cut,
        )
    request_a.surface_borrow.close()
    request_b.surface_borrow.close()


def test_round3_execution_rejects_same_shape_foreign_host_surface_borrow() -> None:
    port = _port()
    request_a, _tool_port_a = _prepared_execution(port)
    request_b, _tool_port_b = _prepared_execution(port)

    assert request_a.prepared_call.tool_surface != request_b.prepared_call.tool_surface
    assert not request_b.surface_borrow.exactly_joins(request_a.prepared_call.tool_surface)
    with pytest.raises(ValueError):
        replace(request_a, surface_borrow=request_b.surface_borrow)

    request_a.surface_borrow.close()
    request_b.surface_borrow.close()


def test_round3_direct_model_rejects_content_drift_before_transport_open(
    monkeypatch,
) -> None:
    port = _port()
    request, _ = _prepared_execution(port)
    owner, candidate = _continuity_candidate(request)
    drifted = replace(
        request,
        compiled_input=replace(request.compiled_input, system_prompt="changed input"),
    )
    opened = []
    monkeypatch.setattr(
        request.prepared_call.call.target.transport,
        "open_stream",
        lambda **kwargs: opened.append(kwargs),
    )
    try:
        with pytest.raises(ValueError):
            port.preflight_execution(
                drifted,
                append_candidate=candidate,
                install_authority=owner.install_authority,
            )
        assert opened == []
    finally:
        request.surface_borrow.close()


def test_stage2_direct_model_real_adapter_path_emits_only_live_payloads() -> None:
    usage_reports = []

    async def observe_usage(_request, report, _permit, _terminal, _anchor_allowed):
        usage_reports.append(report)

    port = _port(usage_observer=observe_usage)
    binding = port._model_runtime.transport_registry(  # noqa: SLF001
        port._transport_timeout  # noqa: SLF001
    ).get("openai_chat_completions")
    binding._adapter._mock_chunks = [
        {"choices": [{"delta": {"content": "hello"}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 4,
                "prompt_cache_hit_tokens": 3,
                "prompt_cache_miss_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 5,
            },
        },
    ]
    request, _tool_port = _prepared_execution(port)

    async def collect() -> list[object]:
        return await _collect_preflighted(port, request)

    values = asyncio.run(collect())
    assert [type(value) for value in values] == [
        TextStartPayload,
        TextDeltaPayload,
        TextEndPayload,
    ]
    assert len(usage_reports) == 1
    assert usage_reports[0].usage is not None
    assert usage_reports[0].usage.input_tokens == 4
    assert usage_reports[0].usage.cached_input_tokens == 3
    assert usage_reports[0].usage.output_tokens == 1
    request.surface_borrow.close()


def test_unknown_catalog_tool_support_sends_once_with_diagnostic() -> None:
    usage_reports = []

    async def observe_usage(_request, report, _permit, _terminal, _anchor_allowed):
        usage_reports.append(report)

    port = _port(
        usage_observer=observe_usage,
        tool_call=None,
    )
    binding = port._model_runtime.transport_registry(  # noqa: SLF001
        port._transport_timeout  # noqa: SLF001
    ).get("openai_chat_completions")
    binding._adapter._mock_chunks = [
        {"choices": [{"delta": {"content": "hello"}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    request, _tool_port = _prepared_execution(port)

    async def collect() -> list[object]:
        return await _collect_preflighted(port, request)

    values = asyncio.run(collect())
    assert [type(value) for value in values] == [
        TextStartPayload,
        TextDeltaPayload,
        TextEndPayload,
    ]
    assert len(usage_reports) == 1
    assert [item.code for item in usage_reports[0].provider_diagnostics] == [
        "catalog_tool_call_support_unknown"
    ]
    request.surface_borrow.close()


@pytest.mark.parametrize(
    ("api", "reason"),
    (
        (
            "openai_chat_completions",
            ProviderOutputIncompleteReason.OUTPUT_TOKEN_LIMIT,
        ),
        (
            "openai_responses",
            ProviderOutputIncompleteReason.OUTPUT_TOKEN_LIMIT,
        ),
    ),
)
def test_round5a1_direct_model_never_promotes_incomplete_adapter_output(
    api: str,
    reason: ProviderOutputIncompleteReason,
) -> None:
    port = _port(api=api)
    binding = port._model_runtime.transport_registry(  # noqa: SLF001
        port._transport_timeout  # noqa: SLF001
    ).get(api)
    if api == "openai_chat_completions":
        binding._adapter._mock_chunks = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "partial"},
                        "finish_reason": None,
                    }
                ]
            },
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
        ]
    else:
        binding._adapter._mock_events = [
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "function_call",
                    "id": "item:1",
                    "status": "completed",
                    "call_id": "call:1",
                    "name": "read_file",
                    "arguments": '{"path":"README.md"}',
                },
            },
            {
                "type": "response.incomplete",
                "response": {
                    "output": [],
                    "incomplete_details": {"reason": "max_output_tokens"},
                },
            },
        ]
    request, _tool_port = _prepared_execution(port)
    with pytest.raises(ProviderModelOutputIncomplete) as captured:
        asyncio.run(_collect_preflighted(port, request))
    assert captured.value.reason is reason
    request.surface_borrow.close()
