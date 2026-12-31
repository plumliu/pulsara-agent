from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from pulsara_agent.llm.adapters.openai.chat_completions import (
    build_chat_completions_payload,
    project_chat_context_bearing_payload_fields,
)
from pulsara_agent.llm.adapters.openai.client import OpenAITransportTimeoutPolicy
from pulsara_agent.llm.adapters.openai.responses import (
    build_responses_payload,
    project_responses_context_bearing_payload_fields,
)
from pulsara_agent.llm.errors import (
    ModelInputBudgetUnavailable,
    ModelContextIdentityMismatch,
    ModelTargetCapabilityMismatch,
)
from pulsara_agent.llm.input import (
    FrozenPromptContent,
    LLMImagePart,
    LLMMessage,
    LLMTextPart,
    ToolSpec,
)
from pulsara_agent.llm.frozen_target import _freeze_provider_physical_call_target
from pulsara_agent.llm.model_catalog import (
    ModelTargetKey,
    ReasoningEffortChoices,
    ReasoningFixedOn,
    ReasoningProviderDefault,
    ReasoningSelectableControls,
    ReasoningToggle,
    ReasoningUnavailable,
    WireApi,
    parse_models_dev_catalog,
    selectable_catalog,
)
from pulsara_agent.llm.model_connections import (
    ModelCallBinding,
    ModelConnectionAuthentication,
    ModelConnectionId,
    ReasoningBudgetSelection,
    ReasoningEffortSelection,
    ReasoningToggleSelection,
    ReasoningWireProfile,
    UserDeclaredModelTarget,
)
from pulsara_agent.llm.model_target import (
    ModelReasoningSelectionInvalid,
    ModelTargetNotExecutable,
    canonicalize_endpoint,
    compatible_reasoning_profiles,
    create_model_connection,
    create_user_declared_model_connection,
    default_reasoning_selection,
    reasoning_wire_fields,
    reconcile_model_call_binding,
    validate_reasoning_selection,
)
from pulsara_agent.llm.provider import RouteWireProfile
from pulsara_agent.llm.request import LLMContext
from pulsara_agent.llm.resolution import (
    resolve_model_call, resolve_model_target, resolve_wire_output_tokens,
)
from pulsara_agent.llm.route_wires import production_route_wire_registry
from pulsara_agent.llm.runtime import ModelRuntimeUnavailable
from pulsara_agent.llm.validation import validate_model_context_shape_for_call
from pulsara_agent.primitives.model_call import ModelCallPurpose
from tests.support.model_config import test_model_binding, test_model_runtime
from tests.test_llm_model_catalog import catalog_fixture


def _resolved(route: str, model: str, api: WireApi):
    catalog = selectable_catalog(parse_models_dev_catalog(catalog_fixture()))
    return create_model_connection(
        catalog=catalog,
        target=ModelTargetKey(route, api, model),
        route_wires=production_route_wire_registry(),
        connection_id=ModelConnectionId('connection:gwnwgrwm3jzh55p233rw3lciq4'),
    )


def _resolved_call(
    route: str,
    model: str,
    api: WireApi,
    selection,
    *,
    fixture: dict[str, object] | None = None,
    profile: ReasoningWireProfile = ReasoningWireProfile.CATALOG_STANDARD,
):
    catalog = selectable_catalog(
        parse_models_dev_catalog(fixture or catalog_fixture())
    )
    connection = create_model_connection(
        catalog=catalog,
        target=ModelTargetKey(route, api, model),
        route_wires=production_route_wire_registry(),
        reasoning_wire_profile=profile,
        connection_id=ModelConnectionId('connection:tsjr6n6baxe2etbc5xzt5letd4'),
    ).config
    binding = ModelCallBinding(connection.id, selection)
    timeout = OpenAITransportTimeoutPolicy(1, 1, 1, 1, None)
    transport_registry = test_model_runtime(
        wire_api=api.value
    ).transport_registry(timeout)
    target = resolve_model_target(
        connection=connection,
        binding=binding,
        catalog=catalog,
        route_wires=production_route_wire_registry(),
        registry=transport_registry,
    )
    call = resolve_model_call(
        target=target,
        binding=binding,
        purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
    )
    context = LLMContext(
        messages=(LLMMessage.user("hello"),),
        context_id="reasoning-wire-golden",
        resolved_model_call_id=call.resolved_model_call_id,
        model_call_index=1,
    )
    return call, context


def _user_declared_call(
    *,
    api: WireApi,
    profile: ReasoningWireProfile,
    reasoning: ReasoningSelectableControls,
    selection: ReasoningEffortSelection | ReasoningToggleSelection,
):
    route_wires = production_route_wire_registry()
    connection = create_user_declared_model_connection(
        model_id="profile-model",
        wire_api=api,
        base_url="https://profiles.example/v1",
        declaration=UserDeclaredModelTarget(
            configuration_name="Typed Profile",
            total_context_tokens=256_000,
            max_output_tokens=8_192,
            tool_call=True,
            reasoning=reasoning,
            authentication=ModelConnectionAuthentication.NONE,
        ),
        route_wires=route_wires,
        reasoning_wire_profile=profile,
        connection_id=ModelConnectionId('connection:aovgfwkuyy4flznihmke26xglu'),
    ).config
    binding = ModelCallBinding(connection.id, selection)
    target = resolve_model_target(
        connection=connection,
        binding=binding,
        catalog=None,
        route_wires=route_wires,
        registry=test_model_runtime(wire_api=api.value).transport_registry(
            OpenAITransportTimeoutPolicy(1, 1, 1, 1, None)
        ),
    )
    call = resolve_model_call(
        target=target,
        binding=binding,
        purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
    )
    return call, LLMContext(
        messages=(LLMMessage.user("hello"),),
        context_id="typed-profile",
        resolved_model_call_id=call.resolved_model_call_id,
        model_call_index=1,
    )


def test_exact_route_wire_and_model_resolve_to_different_control_domains() -> None:
    direct = _resolved(
        "zhipuai", "glm-5.3", WireApi.OPENAI_CHAT_COMPLETIONS
    )
    gateway = _resolved(
        "openrouter", "z-ai/glm-5.2", WireApi.OPENAI_CHAT_COMPLETIONS
    )

    assert default_reasoning_selection(direct.target.reasoning) == (
        ReasoningEffortSelection("high")
    )
    assert default_reasoning_selection(gateway.target.reasoning) == (
        ReasoningEffortSelection("xhigh")
    )
    with pytest.raises(ModelReasoningSelectionInvalid):
        validate_reasoning_selection(
            direct.target.reasoning, ReasoningEffortSelection("xhigh")
        )


@pytest.mark.parametrize("wire_api", tuple(WireApi))
@pytest.mark.parametrize("effort", ("high", "max"))
@pytest.mark.parametrize("output_limit", (4_096, 8_192, 16_384, 128_000, 384_000))
def test_output_allowance_comes_from_provider_limits(
    wire_api: WireApi, effort: str, output_limit: int,
) -> None:
    # PULSARA_PROVIDER_OUTPUT_BUDGET_SPEC.zh.md: no independent local ceiling.
    fixture = catalog_fixture()
    fixture["zhipuai"]["models"]["glm-5.3"]["limit"] = {
        "context": 1_050_000, "input": 922_000, "output": output_limit,
    }
    call, context = _resolved_call(
        "zhipuai", "glm-5.3", wire_api, ReasoningEffortSelection(effort),
        fixture=fixture,
    )
    target = call.target
    budget = target.context_budget
    assert target.limits.default_output_tokens == output_limit
    assert budget.effective_output_tokens == output_limit
    assert budget.pre_margin_input_tokens == 922_000
    assert budget.input_budget_tokens == budget.pre_margin_input_tokens - 8_192
    physical = _freeze_provider_physical_call_target(
        target=target, call=call, maximum_input_tokens=budget.input_budget_tokens,
    )
    assert physical.input_budget.maximum_output_tokens == output_limit
    assert physical.input_budget.effective_output_tokens == output_limit
    assert physical.input_budget.effective_input_budget_tokens == budget.input_budget_tokens
    if wire_api is WireApi.OPENAI_CHAT_COMPLETIONS:
        payload = build_chat_completions_payload(call=call, context=context)
        assert payload["max_completion_tokens"] == output_limit
    else:
        payload = build_responses_payload(call=call, context=context)
        assert payload["max_output_tokens"] == output_limit


def test_wire_output_reduces_only_at_the_shared_context_boundary() -> None:
    runtime = test_model_runtime()
    target = runtime.resolve_target(
        test_model_binding(runtime),
        timeout_policy=OpenAITransportTimeoutPolicy(1, 1, 1, 1, None),
    )
    # Provider output is 8192 here; it is metadata, not a Pulsara default.
    full_output_boundary = 256_000 - 8_192 - 8_192
    assert resolve_wire_output_tokens(
        target=target, final_wire_input_tokens=full_output_boundary,
    ) == 8_192
    assert resolve_wire_output_tokens(
        target=target, final_wire_input_tokens=full_output_boundary + 1,
    ) == 8_191
    assert resolve_wire_output_tokens(
        target=target, final_wire_input_tokens=target.context_budget.input_budget_tokens,
    ) == 1
    with pytest.raises(ModelInputBudgetUnavailable):
        resolve_wire_output_tokens(
            target=target,
            final_wire_input_tokens=target.context_budget.input_budget_tokens + 1,
        )
    assert resolve_wire_output_tokens(target=target, final_wire_input_tokens=0) == 8_192
    with pytest.raises(ValueError):
        resolve_wire_output_tokens(target=target, final_wire_input_tokens=-1)


@pytest.mark.parametrize("near_admission", (False, True))
def test_direct_chat_output_budget_quotes_actual_merged_tool_messages(near_admission: bool) -> None:
    fixture = catalog_fixture()
    fixture["zhipuai"]["models"]["glm-5.3"]["limit"] = {
        "context": 256_000, "input": 256_000, "output": 256_000,
    }
    call, context = _resolved_call(
        "zhipuai", "glm-5.3", WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"), fixture=fixture,
    )
    messages = tuple(
        LLMMessage.tool_call(tool_call_id=f"call:{index}", name="read_file", arguments="{}")
        for index in range(20)
    )
    payload = build_chat_completions_payload(
        call=call, context=replace(context, messages=messages),
    )
    if near_admission:
        # Leave a small real output window. Quoting each tool call as its own
        # assistant message would exceed admission despite the merged request
        # fitting, so this must still produce a valid request.
        room = payload["max_completion_tokens"]
        messages += (LLMMessage.user("x" * (4 * (room - 50))),)
        payload = build_chat_completions_payload(
            call=call, context=replace(context, messages=messages),
        )
    actual = project_chat_context_bearing_payload_fields(payload)
    ordered = tuple(actual.pop("messages"))
    assert len(ordered) == (2 if near_admission else 1)
    assert len(ordered[0]["tool_calls"]) == 20
    actual["messages"] = []
    quote = call.target.token_estimator.estimate_final_wire_json_components(
        fixed_context=actual, ordered_input_items=ordered,
        ordered_input_sources=(None,) * len(ordered),
    )
    assert payload["max_completion_tokens"] == (
        256_000 - call.target.context_budget.safety_margin_tokens - quote.total_input_tokens
    )
    if near_admission:
        assert 1 <= payload["max_completion_tokens"] < 50


@pytest.mark.parametrize("wire_api", tuple(WireApi))
def test_unregistered_models_dev_openai_compatible_route_uses_generic_wire_adapter(
    wire_api: WireApi,
) -> None:
    fixture = {
        "future-provider": {
            "name": "Future Provider",
            "npm": "@ai-sdk/openai-compatible",
            "api": "https://future.example/v1",
            "models": {
                "future-model": {
                    "reasoning": True,
                    "reasoning_options": [
                        {"type": "effort", "values": ["low", "high"]}
                    ],
                    "tool_call": True,
                    "limit": {"context": 256_000, "output": 8_192},
                }
            },
        }
    }
    call, _context = _resolved_call(
        "future-provider",
        "future-model",
        wire_api,
        ReasoningEffortSelection("high"),
        fixture=fixture,
    )

    assert call.target.fact.canonical_endpoint_base_url == "https://future.example/v1"
    assert call.target.fact.route_id == "future-provider"
    assert call.target.fact.model_id == "future-model"
    assert call.target.contract.route_wire.transport_binding_id == (
        "pulsara.openai.chat_completions"
        if wire_api is WireApi.OPENAI_CHAT_COMPLETIONS
        else "pulsara.openai.responses"
    )


def test_deepseek_uses_existing_generic_chat_and_responses_request_builders() -> None:
    chat_call, chat_context = _resolved_call(
        "deepseek",
        "deepseek-v4-flash",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"),
    )
    chat_payload = build_chat_completions_payload(
        call=chat_call, context=chat_context
    )
    assert chat_payload["model"] == "deepseek-v4-flash"
    assert chat_payload["reasoning_effort"] == "high"

    responses_call, responses_context = _resolved_call(
        "deepseek",
        "deepseek-v4-flash",
        WireApi.OPENAI_RESPONSES,
        ReasoningEffortSelection("high"),
    )
    responses_payload = build_responses_payload(
        call=responses_call, context=responses_context
    )
    assert responses_payload["model"] == "deepseek-v4-flash"
    assert responses_payload["reasoning"] == {
        "effort": "high",
        "summary": "auto",
    }


@pytest.mark.parametrize("wire_api", tuple(WireApi))
def test_openai_endpoint_fallback_does_not_duplicate_a_wire_contract(
    wire_api: WireApi,
) -> None:
    fixture = {
        "openai": {
            "name": "OpenAI",
            "npm": "@ai-sdk/openai",
            "models": {
                "gpt-test": {
                    "reasoning": True,
                    "reasoning_options": [
                        {"type": "effort", "values": ["low", "high"]}
                    ],
                    "tool_call": True,
                    "limit": {"context": 256_000, "output": 8_192},
                }
            },
        }
    }
    call, _context = _resolved_call(
        "openai",
        "gpt-test",
        wire_api,
        ReasoningEffortSelection("high"),
        fixture=fixture,
    )

    assert call.target.fact.canonical_endpoint_base_url == "https://api.openai.com/v1"
    assert call.target.contract.route_wire.model_identity_policy.value == (
        "accept_reported"
    )


def test_exact_wire_lowering_belongs_to_generic_wire_api_adapter() -> None:
    direct = _resolved(
        "zhipuai", "glm-5.3", WireApi.OPENAI_CHAT_COMPLETIONS
    )
    gateway = _resolved(
        "openrouter", "z-ai/glm-5.2", WireApi.OPENAI_CHAT_COMPLETIONS
    )

    zhipu = reasoning_wire_fields(
        direct.target, ReasoningEffortSelection("max")
    )
    router = reasoning_wire_fields(
        gateway.target, ReasoningEffortSelection("xhigh")
    )
    zhipu_responses = reasoning_wire_fields(
        _resolved("zhipuai", "glm-5.3", WireApi.OPENAI_RESPONSES).target,
        ReasoningEffortSelection("max"),
    )
    assert dict(zhipu.root) == {"reasoning_effort": "max"}
    assert dict(zhipu.extra_body) == {}
    assert dict(router.root) == {"reasoning_effort": "xhigh"}
    assert dict(router.extra_body) == {}
    assert dict(zhipu_responses.root) == {
        "reasoning": {"effort": "max", "summary": "auto"}
    }
    assert dict(zhipu_responses.extra_body) == {}


@pytest.mark.parametrize("enabled", (False, True))
def test_generic_chat_toggle_lowers_to_reasoning_enabled(enabled: bool) -> None:
    fixture = {
        "future-provider": {
            "name": "Future Provider",
            "npm": "@ai-sdk/openai-compatible",
            "api": "https://future.example/v1",
            "models": {
                "future-toggle-model": {
                    "reasoning": True,
                    "reasoning_options": [{"type": "toggle"}],
                    "tool_call": True,
                    "limit": {"context": 256_000, "output": 8_192},
                }
            },
        }
    }
    selection = ReasoningToggleSelection(enabled)
    call, context = _resolved_call(
        "future-provider",
        "future-toggle-model",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        selection,
        fixture=fixture,
    )

    assert isinstance(call.target.contract.reasoning, ReasoningSelectableControls)
    assert call.target.contract.reasoning.toggle is not None
    assert default_reasoning_selection(call.target.contract.reasoning) == (
        ReasoningToggleSelection(True)
    )
    fields = reasoning_wire_fields(call.target.contract, selection)
    assert dict(fields.root) == {}
    assert dict(fields.extra_body) == {"reasoning": {"enabled": enabled}}

    payload = build_chat_completions_payload(call=call, context=context)
    assert payload["extra_body"] == {"reasoning": {"enabled": enabled}}
    assert "reasoning" not in payload
    assert "reasoning_effort" not in payload
    assert "reasoning" not in project_chat_context_bearing_payload_fields(payload)


@pytest.mark.parametrize(
    ("profile", "selection", "expected_root", "expected_extra"),
    (
        (
            ReasoningWireProfile.ENABLE_THINKING,
            ReasoningToggleSelection(False),
            {},
            {"enable_thinking": False},
        ),
        (
            ReasoningWireProfile.THINKING_TYPE,
            ReasoningToggleSelection(True),
            {},
            {"thinking": {"type": "enabled"}},
        ),
        (
            ReasoningWireProfile.THINKING_EFFORT,
            ReasoningEffortSelection("disabled"),
            {},
            {"thinking": {"type": "disabled"}},
        ),
        (
            ReasoningWireProfile.THINKING_EFFORT,
            ReasoningEffortSelection("enabled"),
            {"reasoning_effort": "high"},
            {"thinking": {"type": "enabled"}},
        ),
        (
            ReasoningWireProfile.BROAD_COMPAT,
            ReasoningEffortSelection("disabled"),
            {"reasoning_effort": "none"},
            {
                "thinking": {"type": "disabled"},
                "enable_thinking": False,
                "reasoning": {"effort": "none"},
            },
        ),
    ),
)
def test_user_declared_chat_reasoning_profiles_have_exact_payload_shapes(
    profile: ReasoningWireProfile,
    selection: ReasoningEffortSelection | ReasoningToggleSelection,
    expected_root: dict[str, object],
    expected_extra: dict[str, object],
) -> None:
    reasoning = (
        ReasoningSelectableControls(toggle=ReasoningToggle())
        if isinstance(selection, ReasoningToggleSelection)
        else ReasoningSelectableControls(
            effort=ReasoningEffortChoices((selection.value,))
        )
    )
    call, context = _user_declared_call(
        api=WireApi.OPENAI_CHAT_COMPLETIONS,
        profile=profile,
        reasoning=reasoning,
        selection=selection,
    )

    payload = build_chat_completions_payload(call=call, context=context)
    for key, value in expected_root.items():
        assert payload[key] == value
    assert payload.get("extra_body") == expected_extra
    projection = project_chat_context_bearing_payload_fields(payload)
    for key in (*expected_root, *expected_extra):
        assert key not in projection
    assert call.target.fact.reasoning_wire_profile == profile.value


@pytest.mark.parametrize(("enabled", "effort"), ((False, "none"), (True, "high")))
def test_user_declared_responses_toggle_profile_has_exact_payload_shape(
    enabled: bool,
    effort: str,
) -> None:
    call, context = _user_declared_call(
        api=WireApi.OPENAI_RESPONSES,
        profile=ReasoningWireProfile.TOGGLE,
        reasoning=ReasoningSelectableControls(toggle=ReasoningToggle()),
        selection=ReasoningToggleSelection(enabled),
    )

    payload = build_responses_payload(call=call, context=context)
    assert payload["reasoning"] == {"effort": effort, "summary": "auto"}
    assert "extra_body" not in payload
    assert "reasoning" not in project_responses_context_bearing_payload_fields(
        payload
    )


def test_chat_only_reasoning_profile_is_rejected_by_responses() -> None:
    def connect(api):
        return create_user_declared_model_connection(
            model_id="local-model",
            wire_api=api,
            base_url="https://profiles.example/v1",
            declaration=UserDeclaredModelTarget(
                configuration_name="Wrong Shape",
                total_context_tokens=256_000,
                max_output_tokens=8_192,
                tool_call=True,
                reasoning=ReasoningSelectableControls(toggle=ReasoningToggle()),
                authentication=ModelConnectionAuthentication.NONE,
            ),
            route_wires=production_route_wire_registry(),
            reasoning_wire_profile=ReasoningWireProfile.ENABLE_THINKING,
        )

    chat = connect(WireApi.OPENAI_CHAT_COMPLETIONS)
    assert chat.target.reasoning_wire.profile is ReasoningWireProfile.ENABLE_THINKING
    with pytest.raises(ModelTargetNotExecutable):
        connect(WireApi.OPENAI_RESPONSES)


def test_generic_adapter_exposes_catalog_effort_without_route_specific_controls() -> None:
    gateway = _resolved(
        "openrouter", "z-ai/glm-5.2", WireApi.OPENAI_RESPONSES
    )

    assert isinstance(gateway.target.reasoning, ReasoningSelectableControls)
    assert gateway.target.reasoning.effort is not None
    assert gateway.target.reasoning.effort.values == ("high", "xhigh")
    assert gateway.target.reasoning.toggle is not None
    assert gateway.target.reasoning.budget is None
    validate_reasoning_selection(
        gateway.target.reasoning, ReasoningToggleSelection(False)
    )
    with pytest.raises(ModelReasoningSelectionInvalid):
        validate_reasoning_selection(
            gateway.target.reasoning, ReasoningBudgetSelection(2048)
        )
    fields = reasoning_wire_fields(
        gateway.target, ReasoningEffortSelection("xhigh")
    )
    assert dict(fields.root) == {
        "reasoning": {"effort": "xhigh", "summary": "auto"}
    }
    assert dict(
        reasoning_wire_fields(
            gateway.target, ReasoningToggleSelection(False)
        ).root
    ) == {"reasoning": {"effort": "none", "summary": "auto"}}
    assert dict(fields.extra_body) == {}


def test_stale_choice_reconciles_to_target_default_but_legal_choice_stays_locked() -> None:
    resolved = _resolved(
        "zhipuai", "glm-5.3", WireApi.OPENAI_CHAT_COMPLETIONS
    )
    stale = ModelCallBinding(
        resolved.config.id, ReasoningEffortSelection("medium")
    )
    updated, changed = reconcile_model_call_binding(
        current=stale,
        connection=resolved.config,
        target=resolved.target,
    )
    assert changed
    assert updated.reasoning == ReasoningEffortSelection("high")

    same, changed = reconcile_model_call_binding(
        current=ModelCallBinding(
            resolved.config.id, ReasoningEffortSelection("max")
        ),
        connection=resolved.config,
        target=resolved.target,
    )
    assert not changed
    assert same.reasoning == ReasoningEffortSelection("max")


def test_adapter_unsupported_reasoning_families_degrade_locally() -> None:
    fixture = catalog_fixture()
    fixture["zhipuai"]["models"]["glm-5.3"]["reasoning_options"] = [  # type: ignore[index]
        {"type": "budget_tokens"}
    ]
    catalog = selectable_catalog(parse_models_dev_catalog(fixture))
    resolved = create_model_connection(
        catalog=catalog,
        target=ModelTargetKey(
            "zhipuai", WireApi.OPENAI_CHAT_COMPLETIONS, "glm-5.3"
        ),
        route_wires=production_route_wire_registry(),
    )
    assert isinstance(resolved.target.reasoning, ReasoningProviderDefault)
    assert default_reasoning_selection(resolved.target.reasoning) is None


def test_unknown_model_and_provider_native_wire_are_not_inferred() -> None:
    catalog = selectable_catalog(parse_models_dev_catalog(catalog_fixture()))
    registry = production_route_wire_registry()
    missing = ModelTargetKey("zhipuai", WireApi.OPENAI_CHAT_COMPLETIONS, "glm")
    assert missing.catalog_key not in catalog.entries
    with pytest.raises(ModelTargetNotExecutable):
        create_model_connection(catalog=catalog, target=missing, route_wires=registry)

    native = ModelTargetKey("filtered", WireApi.OPENAI_RESPONSES, "ordinary-model")
    entry = catalog.require(native.catalog_key)
    assert registry.endpoint_for(entry) is not None
    assert not registry.supports(entry, native.wire_api)
    with pytest.raises(ModelTargetNotExecutable):
        create_model_connection(catalog=catalog, target=native, route_wires=registry)


def test_provider_native_route_cannot_borrow_the_generic_adapter() -> None:
    fixture = catalog_fixture()
    fixture["openrouter"]["npm"] = "@ai-sdk/anthropic"  # type: ignore[index]
    catalog = selectable_catalog(parse_models_dev_catalog(fixture))
    entry = catalog.require(
        ModelTargetKey(
            "openrouter",
            WireApi.OPENAI_CHAT_COMPLETIONS,
            "z-ai/glm-5.2",
        ).catalog_key
    )
    registry = production_route_wire_registry()

    assert not registry.supports(entry, WireApi.OPENAI_CHAT_COMPLETIONS)
    with pytest.raises(ModelTargetNotExecutable):
        create_model_connection(
            catalog=catalog,
            target=ModelTargetKey(
                "openrouter",
                WireApi.OPENAI_CHAT_COMPLETIONS,
                "z-ai/glm-5.2",
            ),
            route_wires=registry,
        )


def test_static_route_defaults_cannot_take_reasoning_field_ownership() -> None:
    for location in ("request_defaults", "request_extra_body"):
        ordinary = RouteWireProfile(**{location: {"temperature": 0.2}})
        assert getattr(ordinary, location)["temperature"] == 0.2
        for field in (
            {"reasoning": {"effort": "high"}},
            {"reasoning_effort": "high"},
            {"thinking": {"type": "enabled"}},
        ):
            with pytest.raises(ValueError):
                RouteWireProfile(**{location: field})


def test_canonical_endpoint_keeps_full_base_path() -> None:
    assert canonicalize_endpoint("https://API.Example.test:443/v1/") == (
        "https://api.example.test/v1"
    )
    assert canonicalize_endpoint("https://api.example.test/v1") != (
        canonicalize_endpoint("https://api.example.test/api/v4")
    )


@pytest.mark.parametrize(
    ("values", "expected"),
    (
        (("low", "high", "max"), ReasoningEffortSelection("high")),
        (("high", "max"), ReasoningEffortSelection("max")),
        (
            ("none", "low", "medium", "high", "xhigh", "max"),
            ReasoningEffortSelection("high"),
        ),
        ((None,), ReasoningEffortSelection(None)),
    ),
)
def test_default_effort_is_the_upper_middle_positive_catalog_choice(
    values: tuple[str | None, ...], expected: ReasoningEffortSelection
) -> None:
    fixture = catalog_fixture()
    fixture["zhipuai"]["models"]["glm-5.3"][  # type: ignore[index]
        "reasoning_options"
    ] = [{"type": "effort", "values": list(values)}]
    catalog = selectable_catalog(parse_models_dev_catalog(fixture))
    resolved = create_model_connection(
        catalog=catalog,
        target=ModelTargetKey(
            "zhipuai", WireApi.OPENAI_CHAT_COMPLETIONS, "glm-5.3"
        ),
        route_wires=production_route_wire_registry(),
    )
    assert default_reasoning_selection(resolved.target.reasoning) == expected


def test_openrouter_disabled_effort_does_not_alias_the_toggle_control() -> None:
    fixture = catalog_fixture()
    fixture["openrouter"]["models"]["z-ai/glm-5.2"][  # type: ignore[index]
        "reasoning_options"
    ][1]["values"] = ["none", "high"]  # type: ignore[index]
    catalog = selectable_catalog(parse_models_dev_catalog(fixture))
    resolved = create_model_connection(
        catalog=catalog,
        target=ModelTargetKey(
            "openrouter",
            WireApi.OPENAI_CHAT_COMPLETIONS,
            "z-ai/glm-5.2",
        ),
        route_wires=production_route_wire_registry(),
    )
    assert dict(
        reasoning_wire_fields(
            resolved.target, ReasoningEffortSelection("none")
        ).root
    ) == {"reasoning_effort": "none"}


def test_reasoning_request_golden_is_not_context_bearing() -> None:
    zhipu_call, zhipu_context = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("max"),
    )
    zhipu_payload = build_chat_completions_payload(
        call=zhipu_call, context=zhipu_context
    )
    assert zhipu_payload["reasoning_effort"] == "max"
    assert "extra_body" not in zhipu_payload
    zhipu_projection = project_chat_context_bearing_payload_fields(zhipu_payload)
    assert "reasoning_effort" not in zhipu_projection
    assert "thinking" not in zhipu_projection

    openai_call, openai_context = _resolved_call(
        "openai",
        "gpt-test",
        WireApi.OPENAI_RESPONSES,
        ReasoningEffortSelection("high"),
        fixture={
            "openai": {
                "name": "OpenAI",
                "npm": "@ai-sdk/openai",
                "models": {
                    "gpt-test": {
                        "reasoning": True,
                        "reasoning_options": [
                            {"type": "effort", "values": ["low", "high"]}
                        ],
                        "tool_call": True,
                        "limit": {"context": 256_000, "output": 8_192},
                    }
                },
            }
        },
    )
    openai_payload = build_responses_payload(
        call=openai_call, context=openai_context
    )
    assert openai_payload["reasoning"] == {
        "effort": "high",
        "summary": "auto",
    }
    assert "reasoning" not in project_responses_context_bearing_payload_fields(
        openai_payload
    )


def test_call_reasoning_selection_does_not_change_target_facts() -> None:
    low, _ = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("low"),
    )
    maximum, _ = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("max"),
    )
    assert low.selected_reasoning == ReasoningEffortSelection("low")
    assert maximum.selected_reasoning == ReasoningEffortSelection("max")
    assert maximum.target.fact == low.target.fact


def test_explicit_tool_rejection_happens_before_provider_open() -> None:
    fixture = {
        "openai": {
            "name": "OpenAI",
            "npm": "@ai-sdk/openai",
            "models": {
                "no-tools": {
                    "reasoning": False,
                    "tool_call": False,
                    "limit": {"context": 256_000, "output": 8_192},
                }
            },
        }
    }
    call, context = _resolved_call(
        "openai",
        "no-tools",
        WireApi.OPENAI_RESPONSES,
        None,
        fixture=fixture,
    )
    validate_model_context_shape_for_call(call=call, context=context)
    context = LLMContext(
        messages=context.messages,
        tools=(ToolSpec("read", "Read a file", {"type": "object"}),),
        context_id=context.context_id,
        resolved_model_call_id=context.resolved_model_call_id,
        model_call_index=context.model_call_index,
    )
    with pytest.raises(ModelTargetCapabilityMismatch):
        validate_model_context_shape_for_call(call=call, context=context)


@pytest.mark.parametrize(
    ("input_modalities", "accepted"),
    (
        (["text", "image"], True),
        (["text"], False),
        (None, True),
    ),
)
def test_frozen_target_input_modalities_gate_image_shape_before_provider_open(
    input_modalities: list[str] | None,
    accepted: bool,
) -> None:
    fixture = catalog_fixture()
    model = fixture["zhipuai"]["models"]["glm-5.3"]  # type: ignore[index]
    if input_modalities is None:
        model.pop("modalities")  # type: ignore[union-attr]
    else:
        model["modalities"] = {"input": input_modalities}  # type: ignore[index]
    call, context = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"),
        fixture=fixture,
    )
    validate_model_context_shape_for_call(call=call, context=context)
    image = LLMImagePart(
        media_type="image/png",
        immutable_bytes=b"validated-image-value",
        width=31,
        height=31,
    )
    context = replace(
        context,
        messages=(
            LLMMessage.user_content(
                FrozenPromptContent(
                    (LLMTextPart("before"), image, LLMTextPart("after"))
                )
            ),
        ),
    )

    expected = None if input_modalities is None else tuple(input_modalities)
    assert call.target.fact.input_modalities == expected
    if accepted:
        validate_model_context_shape_for_call(call=call, context=context)
        validate_model_context_shape_for_call(
            call=call,
            context=replace(
                context,
                messages=(
                    LLMMessage.user_content(FrozenPromptContent((image,))),
                ),
            ),
        )
    else:
        with pytest.raises(ModelTargetCapabilityMismatch):
            validate_model_context_shape_for_call(call=call, context=context)


def test_internal_empty_user_text_keeps_its_existing_closed_shape() -> None:
    call, context = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"),
    )

    validate_model_context_shape_for_call(
        call=call,
        context=replace(context, messages=(LLMMessage.user(""),)),
    )
    with pytest.raises(ModelContextIdentityMismatch):
        validate_model_context_shape_for_call(
            call=call,
            context=replace(
                context,
                messages=(LLMMessage(role=LLMMessage.user("").role),),
            ),
        )


def test_input_modalities_are_part_of_the_frozen_target_identity() -> None:
    text_fixture = catalog_fixture()
    image_fixture = catalog_fixture()
    image_fixture["zhipuai"]["models"]["glm-5.3"]["modalities"] = {  # type: ignore[index]
        "input": ["text", "image"]
    }
    text_call, _ = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"),
        fixture=text_fixture,
    )
    image_call, _ = _resolved_call(
        "zhipuai",
        "glm-5.3",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        ReasoningEffortSelection("high"),
        fixture=image_fixture,
    )

    assert text_call.target.fact.input_modalities == ("text",)
    assert image_call.target.fact.input_modalities == ("text", "image")
    assert text_call.target.fact != image_call.target.fact


@pytest.mark.parametrize("change", ("profile", "endpoint", "key"))
def test_editing_saved_connection_preserves_frozen_epoch_boundary(tmp_path: Path, change: str) -> None:
    from pulsara_agent.settings import LocalSettingsStore, write_local_settings

    runtime = test_model_runtime(
        wire_api="openai_chat_completions",
        reasoning=ReasoningSelectableControls(effort=ReasoningEffortChoices(("low", "high"))),
    )
    store = LocalSettingsStore(tmp_path / "local-settings.yaml")
    write_local_settings(store.path, runtime.settings.read())
    runtime.settings = store
    binding = replace(test_model_binding(runtime), reasoning=ReasoningEffortSelection("high"))
    timeout = OpenAITransportTimeoutPolicy(1, 1, 1, 1, 5)
    target = runtime.resolve_target(binding, timeout_policy=timeout)
    call = resolve_model_call(target=target, binding=binding, purpose=ModelCallPurpose.AGENT_MODEL_LOOP)
    bundle = _freeze_provider_physical_call_target(
        target=target, call=call,
        maximum_input_tokens=target.context_budget.input_budget_tokens,
    ).target_bundle
    connection = runtime.connection(binding)
    changed = (
        replace(connection, reasoning_wire_profile=ReasoningWireProfile.EFFORT) if change == "profile"
        else replace(connection, base_url="https://changed.example/v1") if change == "endpoint"
        else connection
    )
    asyncio.run(store.update_model_connection(connection=changed, api_key="edited-secret"))
    assert runtime.connection(binding).id == connection.id
    assert bundle.target_fact == target.fact
    if change == "key":
        assert runtime.resolve_frozen_target_bundle(bundle, binding=binding, timeout_policy=timeout).fact == target.fact
    else:
        with pytest.raises(ModelRuntimeUnavailable):
            runtime.resolve_frozen_target_bundle(bundle, binding=binding, timeout_policy=timeout)
        assert runtime.resolve_target(binding, timeout_policy=timeout).fact != target.fact


@pytest.mark.parametrize("drift", ("lowerer", "estimator"))
def test_frozen_target_rejects_executable_projection_strategy_drift(
    drift: str,
) -> None:
    runtime = test_model_runtime(wire_api="openai_chat_completions")
    binding = test_model_binding(runtime)
    timeout = OpenAITransportTimeoutPolicy(1, 1, 1, 1, 5)
    target = runtime.resolve_target(binding, timeout_policy=timeout)
    call = resolve_model_call(
        target=target,
        binding=binding,
        purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
    )
    bundle = _freeze_provider_physical_call_target(
        target=target,
        call=call,
        maximum_input_tokens=target.context_budget.input_budget_tokens,
    ).target_bundle
    assert runtime.resolve_frozen_target_bundle(
        bundle, binding=binding, timeout_policy=timeout
    ).fact == target.fact
    if drift == "lowerer":
        key, contract = next(iter(runtime.route_wires._dialect_contracts.items()))
        profile = contract.reasoning_contract(contract.default_reasoning_profile)

        def drifted_lowerer(selection, controls):
            return profile.lower_reasoning(selection, controls)

        profiles = dict(contract.reasoning_profiles)
        profiles[contract.default_reasoning_profile] = replace(
            profile,
            lower_reasoning=drifted_lowerer,
        )
        runtime.route_wires._dialect_contracts[key] = replace(
            contract,
            reasoning_profiles=profiles,
        )
    else:
        bundle = replace(
            bundle,
            estimator=replace(bundle.estimator, implementation_type=object),
        )

    with pytest.raises(ModelRuntimeUnavailable):
        runtime.resolve_frozen_target_bundle(
            bundle,
            binding=binding,
            timeout_policy=timeout,
        )


@pytest.mark.parametrize(
    ("reasoning", "options", "expected_type"),
    (
        (False, None, ReasoningUnavailable),
        (True, [], ReasoningFixedOn),
        (True, None, ReasoningProviderDefault),
    ),
)
def test_no_selector_targets_omit_reasoning_request_fields(
    reasoning: bool,
    options: list[object] | None,
    expected_type: type,
) -> None:
    model: dict[str, object] = {
        "reasoning": reasoning,
        "tool_call": True,
        "limit": {"context": 256_000, "output": 8_192},
    }
    if options is not None:
        model["reasoning_options"] = options
    fixture = {
        "openrouter": {
            "name": "OpenRouter",
            "npm": "@openrouter/ai-sdk-provider",
            "api": "https://openrouter.ai/api/v1",
            "models": {"fixture/no-selector": model},
        }
    }
    call, context = _resolved_call(
        "openrouter",
        "fixture/no-selector",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        None,
        fixture=fixture,
    )
    assert isinstance(call.target.contract.reasoning, expected_type)
    payload = build_chat_completions_payload(call=call, context=context)
    assert "reasoning" not in payload
    assert "reasoning_effort" not in payload
    assert "extra_body" not in payload


def test_models_dev_fixed_on_model_can_select_thinking_type_profile() -> None:
    fixture = {
        "moonshotai-cn": {
            "name": "Moonshot AI CN",
            "npm": "@ai-sdk/openai-compatible",
            "api": "https://api.moonshot.cn/v1",
            "models": {
                "kimi-k2.7-code": {
                    "reasoning": True,
                    "reasoning_options": [],
                    "tool_call": True,
                    "limit": {"context": 262_144, "output": 262_144},
                }
            },
        }
    }
    call, context = _resolved_call(
        "moonshotai-cn",
        "kimi-k2.7-code",
        WireApi.OPENAI_CHAT_COMPLETIONS,
        None,
        fixture=fixture,
        profile=ReasoningWireProfile.THINKING_TYPE,
    )

    assert isinstance(call.target.contract.reasoning, ReasoningFixedOn)
    assert call.target.fact.reasoning_wire_profile == "thinking_type"
    payload = build_chat_completions_payload(call=call, context=context)
    assert payload["extra_body"] == {"thinking": {"type": "enabled"}}
    # The shared provider context is a real bound; no fixed local output cap.
    assert call.target.context_budget.effective_output_tokens == 262_144
    assert call.target.context_budget.input_budget_tokens == 262_144 - 1 - 8_192
    assert 250_000 < payload["max_completion_tokens"] < 262_144

    entry = selectable_catalog(parse_models_dev_catalog(fixture)).require(
        call.target.contract.key.catalog_key
    )
    route_wire = production_route_wire_registry().contract_for(
        entry,
        WireApi.OPENAI_CHAT_COMPLETIONS,
    )
    assert ReasoningWireProfile.THINKING_TYPE in compatible_reasoning_profiles(
        entry.reasoning,
        route_wire,
    )


@pytest.mark.parametrize("input_modalities", (None, ("text",), ("text", "image")))
@pytest.mark.parametrize("output_limit", (12_000, 128_000))
def test_user_declared_target_resolves_without_catalog_and_uses_generic_chat(
    input_modalities: tuple[str, ...] | None, output_limit: int,
) -> None:
    route_wires = production_route_wire_registry()
    resolved = create_user_declared_model_connection(
        model_id="local-model",
        wire_api=WireApi.OPENAI_CHAT_COMPLETIONS,
        base_url="http://127.0.0.1:9000/v1/",
        declaration=UserDeclaredModelTarget(
            configuration_name="Local Gateway",
            input_modalities=input_modalities,
            total_context_tokens=300_000,
            max_output_tokens=output_limit,
            tool_call=True,
            reasoning=ReasoningSelectableControls(
                effort=ReasoningEffortChoices(("low", "high"))
            ),
            authentication=ModelConnectionAuthentication.NONE,
        ),
        route_wires=route_wires,
        reasoning_wire_profile=ReasoningWireProfile.EFFORT,
        connection_id=ModelConnectionId('connection:2i3zbrkopewgthng3jvqzw64ai'),
    )
    binding = ModelCallBinding(
        resolved.config.id,
        ReasoningEffortSelection("high"),
    )
    registry = test_model_runtime(
        wire_api=WireApi.OPENAI_CHAT_COMPLETIONS.value
    ).transport_registry(OpenAITransportTimeoutPolicy(1, 1, 1, 1, None))
    target = resolve_model_target(
        connection=resolved.config,
        binding=binding,
        catalog=None,
        route_wires=route_wires,
        registry=registry,
    )
    call = resolve_model_call(
        target=target,
        binding=binding,
        purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
    )
    context = LLMContext(
        messages=(LLMMessage.user("hello"),),
        context_id="custom-target",
        resolved_model_call_id=call.resolved_model_call_id,
        model_call_index=1,
    )

    assert target.contract.target_facts.route_name == "Local Gateway"
    assert target.contract.target_facts.limits.total_context_tokens == 300_000
    assert target.context_budget.effective_output_tokens == output_limit
    assert target.context_budget.input_budget_tokens == 300_000 - 1 - 8_192
    assert target.contract.target_facts.input_modalities == input_modalities
    assert target.fact.input_modalities == input_modalities
    assert target.contract.canonical_endpoint_base_url == "http://127.0.0.1:9000/v1"
    payload = build_chat_completions_payload(call=call, context=context)
    assert payload["reasoning_effort"] == "high"
    assert payload["max_completion_tokens"] == output_limit

    image_context = replace(
        context,
        messages=(LLMMessage.user_content(FrozenPromptContent((
            LLMImagePart(
                media_type="image/png", immutable_bytes=b"validated-image-value",
                width=31, height=31,
            ),
        ))),),
    )
    if input_modalities == ("text",):
        validate_model_context_shape_for_call(call=call, context=context)
        with pytest.raises(ModelTargetCapabilityMismatch):
            validate_model_context_shape_for_call(call=call, context=image_context)
    else:
        validate_model_context_shape_for_call(call=call, context=image_context)


def test_user_declared_responses_toggle_is_a_typed_profile() -> None:
    resolved = create_user_declared_model_connection(
        model_id="local-model",
        wire_api=WireApi.OPENAI_RESPONSES,
        base_url="http://127.0.0.1:9000/v1",
        declaration=UserDeclaredModelTarget(
            configuration_name="Responses Toggle",
            total_context_tokens=256_000,
            max_output_tokens=8_192,
            tool_call=True,
            reasoning=ReasoningSelectableControls(toggle=ReasoningToggle()),
            authentication=ModelConnectionAuthentication.NONE,
        ),
        route_wires=production_route_wire_registry(),
        reasoning_wire_profile=ReasoningWireProfile.TOGGLE,
    )
    assert resolved.target.reasoning_wire.profile is ReasoningWireProfile.TOGGLE
