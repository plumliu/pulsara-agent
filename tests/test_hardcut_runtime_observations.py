"""Current source envelopes, exact content and append-only compilation."""

from dataclasses import replace
from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from pulsara_agent.identity import random_id
from pulsara_agent.conversation_kernel.context_sources import (
    KernelContextSourceCollector,
    observation_source,
)
from pulsara_agent.conversation_kernel.direct_model import (
    DirectKernelModelPort,
    KernelModelPreparationRequest,
)
from pulsara_agent.model_input.compiler import StructuredModelInputCompiler
from pulsara_agent.model_input.contracts import (
    CanonicalInputOriginKind,
    CanonicalModelInputIdentity,
    CanonicalModelInputSnapshot,
    CollectedContextSources,
    ContextChannel,
    ContextSourceCandidate,
    ContextSourceKind,
    FrozenProviderInputItem,
    FrozenProviderInputItemKind,
    ModelInputScopeKind,
    StructuredModelInputCompileRequest,
    canonical_model_input_identity_fingerprint,
    canonical_model_input_snapshot_fingerprint,
)
from pulsara_agent.model_input.continuity import (
    InstalledObservationState,
    RuntimeObservationItem,
    encode_runtime_observation,
)
from pulsara_agent.llm.input import LLMMessage, LLMTextPart, join_text_content
from pulsara_agent.primitives.model_call import ModelCallPurpose
from tests.support.model_config import (
    test_model_binding as model_binding,
    test_model_runtime as model_runtime,
)
from tests.support.round3 import (
    StructuredToolPort,
    prepare_test_model_call,
    static_canonical_compile_facts,
)


def request(*, source_text="working", hook=None, maximum_input_tokens=100_000, capture_prepared=None):
    session, turn, entry, binding = (
        random_id(kind) for kind in ("session", "turn", "entry", "binding")
    )
    fields = dict(
        session_id=session,
        turn_id=turn,
        initial_entry_id=entry,
        context_binding_revision_id=binding,
        provider_input_through_sequence=1,
        conversation_scope_kind=ModelInputScopeKind.ROOT,
    )
    identity = CanonicalModelInputIdentity(
        **fields,
        identity_fingerprint=canonical_model_input_identity_fingerprint(**fields),
    )
    items = (
        FrozenProviderInputItem(
            FrozenProviderInputItemKind.USER,
            entry,
            1,
            turn,
            (LLMTextPart("do work"),),
            input_origin=CanonicalInputOriginKind.HUMAN_MESSAGE,
        ),
    )
    canonical = CanonicalModelInputSnapshot(
        identity,
        items,
        7,
        canonical_model_input_snapshot_fingerprint(
            identity=identity,
            items=items,
            canonical_expanded_bytes=7,
            closures=(),
            late_outcomes=(),
        ),
    )
    runtime = model_runtime(model_id="test-pro", wire_api="openai_chat_completions")
    port = DirectKernelModelPort(model_runtime=runtime)
    surface = StructuredToolPort(object(), tool_names=()).snapshot_tool_surface(
        conversation_scope_kind=ModelInputScopeKind.ROOT
    )
    prepared = prepare_test_model_call(
        port,
        KernelModelPreparationRequest(
            session_id=session,
            turn_id=turn,
            model_call_index=1,
            purpose=ModelCallPurpose.AGENT_MODEL_LOOP,
            maximum_input_tokens=maximum_input_tokens,
            binding=model_binding(runtime),
            tool_surface=surface,
        ),
    )
    if capture_prepared is not None:
        capture_prepared.append((port, prepared))
    sources = CollectedContextSources(
        (
            ContextSourceCandidate(
                ContextSourceKind.BASE_SYSTEM, ContextChannel.SYSTEM, "SYSTEM", 0
            ),
            observation_source(
                ContextSourceKind.APPROVED_PLAN,
                (RuntimeObservationItem(source_text),),
                31,
            ),
        ),
        hook_context=hook,
        observation_state=InstalledObservationState(),
    )
    return StructuredModelInputCompileRequest(
        random_id("context"),
        1,
        canonical,
        static_canonical_compile_facts(canonical),
        prepared.compile_binding,
        sources,
        dispatch_anchor_entry_id=entry,
    )


def test_public_observation_preserves_order_and_exact_targets():
    target = {"kind": "PATH", "path": "/tmp/a"}
    message = encode_runtime_observation(
        source_kind=ContextSourceKind.USER_ACTIONS,
        body=(
            RuntimeObservationItem("first", target),
            RuntimeObservationItem("second"),
        ),
    )
    assert json.loads(join_text_content(message.content)) == {
        "pulsara_runtime_observation": {
            "source": "USER_ACTIONS",
            "body": [{"text": "first", "target": target}, {"text": "second"}],
        }
    }


def test_full_approved_plan_exceeds_former_source_cap_without_rewrite():
    text = '"\\\n' * (400_000)
    compiled = StructuredModelInputCompiler().compile(request(source_text=text))
    observation = json.loads(join_text_content(compiled.messages[0].content))
    assert observation["pulsara_runtime_observation"]["body"] == [{"text": text}]
    assert join_text_content(compiled.messages[-1].content) == "do work"


def test_hook_is_independent_after_trigger_and_keeps_duplicate_events():
    text = '{"pulsara_hook_context":[{"event":"PostToolUse","text":"same"},{"event":"PostToolUse","text":"same"}]}'
    compiled = StructuredModelInputCompiler().compile(
        request(hook=LLMMessage.user(text))
    )
    assert join_text_content(compiled.messages[-2].content) == "do work"
    assert join_text_content(compiled.messages[-1].content) == text
    assert len(json.loads(text)["pulsara_hook_context"]) == 2


def test_turn_context_does_not_repeat_on_ordinary_call_and_idle_compaction():
    instant = datetime(2026, 11, 16, tzinfo=timezone.utc)
    zone = ZoneInfo("Asia/Shanghai")
    collector = KernelContextSourceCollector(
        workspace_kind="project",
        workspace_root="/tmp",
        capability_composer=None,
        base_system_prompt="SYSTEM",
        display_timezone=zone,
        clock=lambda: instant,
    )
    facts = request().canonical_facts
    fields = dict(
        tool_surface=None,
        canonical_facts=facts,
        tool_exposure_plan=None,
        skill_dispatch_view=None,
        skill_owner_snapshot=None,
    )
    first = collector.freeze_non_trigger_sources(**fields, new_context=True)
    assert [part.source_kind for part in first.candidates] == [
        ContextSourceKind.BASE_SYSTEM,
        ContextSourceKind.TURN_CONTEXT,
    ]
    state = InstalledObservationState(
        last_turn_id=facts.canonical_input.identity.turn_id
    )
    repeated = collector.freeze_non_trigger_sources(**fields, previous_state=state)
    assert [part.source_kind for part in repeated.candidates] == [
        ContextSourceKind.BASE_SYSTEM
    ]
    idle = collector.freeze_non_trigger_sources(
        **fields, new_context=True, allow_turn_observations=False
    )
    assert [part.source_kind for part in idle.candidates] == [
        ContextSourceKind.BASE_SYSTEM
    ]
    active = collector.freeze_non_trigger_sources(
        **fields, previous_state=state, new_context=True, active_compaction=True
    )
    body = json.loads(active.candidates[1].text)["pulsara_runtime_observation"]["body"]
    local = instant.astimezone(zone)
    assert zone.key in body[0]["text"] and local.isoformat()[-6:] in body[0]["text"]
    assert facts.run_permission_snapshot.effective_mode.value in body[1]["text"]
    assert local.isoformat() in body[2]["text"]


def test_mcp_schema_diff_survives_notready_and_ignores_aba_aliases():
    from types import SimpleNamespace as NS
    from pulsara_agent.conversation_kernel.context_sources import (
        _mcp_changes,
        _mcp_comparison_snapshot,
    )
    from pulsara_agent.primitives.context import freeze_json

    def owner(*, description="old", status="READY", alias="remote_alias"):
        server = NS(
            server_id="server1",
            configuration=NS(transport="endpoint", auth="no-auth", public_headers=()),
            connection_target={"url": "https://service.example/mcp"},
            runtime_source=None,
            display_name="Service",
            status=NS(value=status),
            sanitized_instructions="Use it",
            scope_subagents=False,
        )
        semantic = NS(
            server_id="server1",
            configuration=NS(transport="endpoint", auth="no-auth", public_headers=()),
            remote_tool_name="lookup",
            description=description,
            provider_tool_name=alias,
            input_schema=freeze_json({"type": "object"}),
            output_schema=None,
            root_visible=True,
            subagent_visible=False,
        )
        tool = NS(
            semantic=semantic,
            policy=NS(effect_kind="READ_ONLY", parallel_safe=True, timeout_ms=1000),
        )
        return NS(
            catalog_snapshot=NS(servers=(server,)),
            inspection_inputs=(tool,) if status == "READY" else (),
        )

    first = _mcp_comparison_snapshot(None, owner())
    assert not _mcp_changes(
        first, _mcp_comparison_snapshot(first, owner(alias="different_alias"))
    )
    unavailable = _mcp_comparison_snapshot(first, owner(status="FAILED"))
    assert unavailable.inspection_inputs == first.inspection_inputs
    offline, = _mcp_changes(first, unavailable)
    assert offline.target == freeze_json(first.catalog_snapshot.servers[0].connection_target)
    restored = _mcp_comparison_snapshot(
        unavailable, owner(description="new instructions")
    )
    recovered, = _mcp_changes(unavailable, restored)
    ready_only, = _mcp_changes(unavailable, first)
    changed_only, = _mcp_changes(first, restored)
    assert recovered.target == ready_only.target == changed_only.target == offline.target
    assert recovered not in (offline, ready_only, changed_only)
    assert ready_only != changed_only
    assert not _mcp_changes(first, _mcp_comparison_snapshot(first, owner()))
    changed = owner()
    changed.catalog_snapshot.servers[0].configuration.transport = "changed endpoint"
    notice, = _mcp_changes(first, _mcp_comparison_snapshot(first, changed))
    assert notice.target == offline.target
    assert notice not in (offline, ready_only, changed_only)


def test_memory_reads_only_real_root_human_and_carries_uninstalled_candidate():
    import asyncio
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from pulsara_agent.conversation_kernel.provider_dispatch import (
        ProviderDispatchCoordinator,
    )
    from pulsara_agent.conversation_kernel.memory.contracts import (
        MemoryObservationCandidate,
        MemoryObservationState,
        MemoryObservationText,
        FrozenMemoryTriggerPolicy,
        AutomaticMemoryTriggerDisposition,
        MemoryUsePolicy,
    )
    from pulsara_agent.model_input.contracts import CapabilityActivationSubjectKind

    req = request()
    previous = MemoryObservationState()
    next_state = MemoryObservationState(preferences=(), recall=())

    def classify(text):
        return FrozenMemoryTriggerPolicy(
            AutomaticMemoryTriggerDisposition.ELIGIBLE,
            MemoryUsePolicy.WRITE_DISABLED_BY_USER
            if text == "do not save this"
            else MemoryUsePolicy.ENABLED,
            True,
        )

    support = NS(
        available=True,
        classify_trigger=classify,
        prepare_observation=AsyncMock(
            return_value=MemoryObservationCandidate(
                (MemoryObservationText("memory text"),), next_state
            )
        ),
    )
    owner = ProviderDispatchCoordinator.__new__(ProviderDispatchCoordinator)
    owner._memory_support = support
    original = replace(
        req.sources, observation_state=InstalledObservationState(memory=previous)
    )

    async def scenario():
        ordinary, policy = await owner._prepare_human_memory(
            sources=original,
            facts=req.canonical_facts,
            activation=None,
            human_texts=("background",),
            inherited_policy=MemoryUsePolicy.ENABLED,
            resets_policy=False,
            model_surface=NS(tool_specs=()),
        )
        assert ordinary is original and support.prepare_observation.await_count == 0
        selected, policy = await owner._prepare_human_memory(
            sources=original,
            facts=req.canonical_facts,
            activation=CapabilityActivationSubjectKind.ROOT_HUMAN_PROMPT,
            human_texts=("remember preference", "do not save this"),
            inherited_policy=MemoryUsePolicy.ENABLED,
            resets_policy=True,
            model_surface=NS(tool_specs=(NS(name="remember"),)),
        )
        assert policy is MemoryUsePolicy.WRITE_DISABLED_BY_USER
        assert selected.observation_state.memory is next_state
        assert original.observation_state.memory is previous
        assert ContextSourceKind.MEMORY_RECALL in {
            item.source_kind for item in selected.candidates
        }
        assert ContextSourceKind.MEMORY_WRITE_HINT not in {
            item.source_kind for item in selected.candidates
        }

    asyncio.run(scenario())


def test_pending_native_fallback_keeps_source_frontier_and_leaves_range_undelivered():
    from pulsara_agent.conversation_kernel.native_tool_delivery import (
        NativeResultPosition,
        project_native_tool_page,
        bind_native_observation,
        resolve_tool_result_next,
    )
    from pulsara_agent.model_input.contracts import (
        ProviderToolCall,
        ProviderToolResultContextMetadata,
        provider_input_item_fingerprint,
    )
    from pulsara_agent.primitives.context import freeze_json, thaw_json
    from pulsara_agent.primitives.tool_observation import (
        freeze_tool_observation_timing_fact,
        ToolObservationOrigin,
    )

    req = request()
    identity = req.canonical_input.identity
    assistant_entry, result_entry = random_id("entry"), random_id("entry")
    now = datetime(2026, 11, 16, tzinfo=timezone.utc)
    page = project_native_tool_page(
        session_id=identity.session_id,
        entry_id=result_entry,
        value={
            "meta": {"status": "SUCCESS"},
            "content": [{"type": "text", "value": "complete saved content"}],
        },
        image_reader=lambda _: None,
        start=NativeResultPosition(0),
    )
    page = bind_native_observation(page, observed_at=now, duration_microseconds=12)
    timing = freeze_tool_observation_timing_fact(
        session_id=identity.session_id,
        turn_id=identity.turn_id,
        observed_at=now,
        observation_duration_microseconds=12,
        tool_reported_duration_microseconds=None,
        observation_origin=ToolObservationOrigin.BUILTIN,
    )
    metadata = ProviderToolResultContextMetadata(
        identity.session_id,
        random_id("result"),
        result_entry,
        "SUCCESS",
        None,
        timing,
    )
    assistant = FrozenProviderInputItem(
        FrozenProviderInputItemKind.ASSISTANT_TOOL_REQUEST,
        assistant_entry,
        2,
        identity.turn_id,
        (),
        tool_calls=(ProviderToolCall("call:1", "test_tool", freeze_json({})),),
    )
    result = FrozenProviderInputItem(
        FrozenProviderInputItemKind.TOOL_RESULT,
        result_entry,
        3,
        identity.turn_id,
        (LLMTextPart(page.canonical_text),),
        tool_call_id="call:1",
        tool_request_entry_id=assistant_entry,
        tool_result_context=metadata,
        tool_result_body_text=page.canonical_text,
        tool_call_ordinal=0,
        native_page=page,
    )
    fields = dict(
        session_id=identity.session_id,
        turn_id=identity.turn_id,
        initial_entry_id=identity.initial_entry_id,
        context_binding_revision_id=identity.context_binding_revision_id,
        provider_input_through_sequence=3,
        conversation_scope_kind=identity.conversation_scope_kind,
    )
    identity = CanonicalModelInputIdentity(
        **fields,
        identity_fingerprint=canonical_model_input_identity_fingerprint(**fields),
    )
    items = (*req.canonical_input.items, assistant, result)
    canonical = CanonicalModelInputSnapshot(
        identity,
        items,
        1000,
        canonical_model_input_snapshot_fingerprint(
            identity=identity,
            items=items,
            canonical_expanded_bytes=1000,
            closures=(),
            late_outcomes=(),
        ),
    )
    req = replace(
        req,
        canonical_input=canonical,
        canonical_facts=static_canonical_compile_facts(canonical),
    )
    compiler = StructuredModelInputCompiler()
    normal = compiler.compile(req)
    fallback = compiler.compile(req, unavailable_native_pages=True)
    a, b = normal.tool_result_decisions[0], fallback.tool_result_decisions[0]
    assert a.source_entry_fingerprint == b.source_entry_fingerprint
    projection = thaw_json(b.native_projection)
    assert projection["start"] == projection["end"] == [0, 0]
    source, start = resolve_tool_result_next(
        projection["next"], session_id=identity.session_id
    )
    assert source == result_entry and start == NativeResultPosition(0)
    assert thaw_json(a.native_projection) == page.projection_facts()
    assert join_text_content(normal.messages[-1].content) == page.canonical_text
    assert projection["page_error"] in join_text_content(fallback.messages[-1].content)
    assert "complete saved content" not in join_text_content(
        fallback.messages[-1].content
    )
    restored = replace(
        result,
        content=(LLMTextPart("different frozen presentation"),),
        tool_result_body_text="different frozen presentation",
        native_page=None,
    )
    assert provider_input_item_fingerprint(restored) == provider_input_item_fingerprint(
        result
    )


def test_compile_diagnostics_project_actual_single_value_decisions():
    from pulsara_agent.model_input.diagnostics import (
        project_model_input_compile_observation,
    )

    compiled = StructuredModelInputCompiler().compile(request())
    value = project_model_input_compile_observation(
        model_call_index=1, compiled=compiled
    ).public_payload()
    assert value["omitted_source_count"] == 0
    assert len(value["decision_samples"]) == 2
    assert all(item["included"] for item in value["decision_samples"])


def test_large_cell_is_complete_and_fails_only_at_actual_provider_budget():
    import pytest
    from pulsara_agent.ports.terminal_observation import CellOutputContent
    captured=[]
    req=request(maximum_input_tokens=1000,capture_prepared=captured)
    port,prepared=captured[0]
    text='x'*(17<<20)
    value=CellOutputContent(cell_id=random_id('cell'),source_turn_id=req.canonical_input.identity.turn_id,
        source_exec_attempt_id=random_id('attempt'),record_sequence=1,
        record={'kind':'log','content':[{'type':'text','value':text}]})
    original=req.canonical_input.items[0]
    item=replace(original,item_kind=FrozenProviderInputItemKind.TERMINAL_OBSERVATION,
        content=value.content.parts,input_origin=CanonicalInputOriginKind.CELL_OUTPUT,cell_output_source=value.source)
    canonical=replace(req.canonical_input,items=(item,),canonical_expanded_bytes=value.resource_quote.canonical_expanded_bytes,
        snapshot_fingerprint=canonical_model_input_snapshot_fingerprint(identity=req.canonical_input.identity,
            items=(item,),canonical_expanded_bytes=value.resource_quote.canonical_expanded_bytes,closures=(),late_outcomes=()))
    req=replace(req,canonical_input=canonical,canonical_facts=static_canonical_compile_facts(canonical),
        sources=replace(req.sources,candidates=(req.sources.candidates[0],)))
    compiled=StructuredModelInputCompiler().compile(req)
    label, output = compiled.messages[0].content
    assert value.cell_id in label.text and value.source.kind in label.text
    assert output == LLMTextPart(text)
    measured=port.freeze_wire_measurement(call=prepared.call,compile_binding=prepared.compile_binding,
        native_projection_set=prepared.native_projection_set,semantic_input=compiled,replay_hydration=None)
    assert measured.quote.budget_input_tokens>measured.quote.effective_input_budget_tokens
    with pytest.raises(ValueError):
        measured.prepare_executable_plan()


def test_mcp_notice_targets_are_consumable_local_and_plugin_query_targets(tmp_path):
    from types import SimpleNamespace as NS
    from pulsara_agent.capability.source_query import parse_query
    from pulsara_agent.conversation_kernel.capability_targets import mcp_connection_target
    from pulsara_agent.conversation_kernel.context_sources import _mcp_changes
    from pulsara_agent.mcp_config import LocalConfiguredMcpRuntimeSource,ManagedPackageMcpRuntimeSource
    from pulsara_agent.plugins.mcp_adapter import framed_plugin_mcp_server_id
    from pulsara_agent.primitives.context import thaw_json
    plugin_id='catalog-plugin'
    sources=(('local-service',LocalConfiguredMcpRuntimeSource()),
        (framed_plugin_mcp_server_id(plugin_id,'package-service'),ManagedPackageMcpRuntimeSource(
            store_scope_key='user',package_owner_key=plugin_id,package_install_id=random_id('package'))))
    for server_id,origin in sources:
        target=mcp_connection_target(server_id=server_id,runtime_source=origin,
            workspace_root=tmp_path/'workspace',pulsara_home=tmp_path/'home',user_config_path=tmp_path/'home'/'mcp.json')
        server=NS(server_id=server_id,runtime_source=origin,connection_target=target,configuration=None,
            display_name='Service',status=NS(value='READY'),sanitized_instructions='',scope_subagents=False)
        notice=_mcp_changes(NS(catalog_snapshot=NS(servers=()),inspection_inputs=()),NS(catalog_snapshot=NS(servers=(server,)),inspection_inputs=()))[0]
        actual=thaw_json(notice.target)
        assert parse_query({'kind':'MCP','target':actual})['target']==target
        assert actual==target
        assert actual['server_id']==('local-service' if isinstance(origin,LocalConfiguredMcpRuntimeSource) else 'package-service')


def test_cell_projection_labels_actual_source_and_preserves_occurrence_order():
    from pulsara_agent.model_input.contracts import provider_input_item_fingerprint
    from pulsara_agent.model_input.lowering import lower_canonical_item
    from pulsara_agent.ports.terminal_observation import CellOutputSource
    from tests.support.images import bound_test_image

    import base64
    image = bound_test_image('image/png', base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+yHWQAAAAASUVORK5CYII='), 1, 1)
    source = CellOutputSource(random_id('cell'), 7, 'return')
    item = FrozenProviderInputItem(FrozenProviderInputItemKind.TERMINAL_OBSERVATION,
        random_id('entry'), 1, random_id('turn'),
        (LLMTextPart('before'), image, LLMTextPart('after')),
        input_origin=CanonicalInputOriginKind.CELL_OUTPUT, cell_output_source=source)
    message = lower_canonical_item(item).message
    label = message.content[0].text
    assert source.cell_id in label and source.kind in label
    next_record = replace(item, cell_output_source=replace(source, record_sequence=8))
    assert lower_canonical_item(next_record).message.content[0] != message.content[0]
    assert message.content[1] == LLMTextPart('before')
    assert message.content[-1] == LLMTextPart('after')
    assert message.content[-2] is image
    assert len(message.content) == 5  # source label, text, IMAGE_REF, image, text
    assert provider_input_item_fingerprint(item) != provider_input_item_fingerprint(
        next_record)


@pytest.mark.parametrize('api', ['openai_chat_completions', 'openai_responses'])
def test_text_only_cell_projects_each_image_in_place_in_actual_wire(api):
    from io import BytesIO
    from PIL import Image
    from pulsara_agent.model_input.contracts import provider_input_item_fingerprint
    from pulsara_agent.ports.terminal_observation import CellOutputSource
    from pulsara_agent.primitives.context import thaw_json
    from tests.support.images import bound_test_image
    from tests.test_stage2_direct_model import _prepared_execution

    encoded = BytesIO()
    Image.new('RGB', (2, 2), (11, 22, 33)).save(encoded, 'PNG')
    image = bound_test_image('image/png', encoded.getvalue(), 2, 2)
    source = CellOutputSource(random_id('cell'), 3, 'return')
    content = (LLMTextPart('before'), image, LLMTextPart('between'), image, LLMTextPart('after'))
    item = FrozenProviderInputItem(FrozenProviderInputItemKind.TERMINAL_OBSERVATION,
        random_id('entry'), 1, 'turn:klmmazz67vfgsfsvg6ceqgdsfu', content,
        input_origin=CanonicalInputOriginKind.CELL_OUTPUT, cell_output_source=source)
    fingerprint = provider_input_item_fingerprint(item)
    port = DirectKernelModelPort(model_runtime=model_runtime(model_id='test-pro',
        wire_api=api, input_modalities=('text',)))
    prepared, _ = _prepared_execution(port, canonical_items=(item,))
    try:
        messages = prepared.compiled_input.messages
        assert len(messages) == 1
        parts = messages[0].content
        assert source.cell_id in parts[0].text and source.kind in parts[0].text
        assert parts[1] == LLMTextPart('before')
        assert parts[3] == parts[6] and parts[3].text
        assert parts[4] == LLMTextPart('between') and parts[7] == LLMTextPart('after')
        for index in (2, 5):
            assert json.loads(parts[index].text)['pulsara_image']['target'] == {
                'kind':'IMAGE_REF', 'image_ref':image.image_ref}
        assert all(isinstance(part, LLMTextPart) for part in parts)
        wire = json.dumps([thaw_json(value) for value in prepared.wire_input_plan.materialization.ordered_input_items], ensure_ascii=False)
        assert wire.count(json.dumps(parts[3].text, ensure_ascii=False)[1:-1]) == 2
        assert wire.count(image.image_ref) == 2
        assert 'image_url' not in wire and 'input_image' not in wire and 'data:image' not in wire
        assert prepared.wire_input_plan.quote.final_wire_visual_image_tokens == 0
        assert prepared.wire_input_plan.quote.raw_final_wire_estimated_input_tokens > 0
        placement, = prepared.compiled_input.message_placements
        assert placement.origin_entry_id == item.source_entry_id
        assert placement.origin_item_fingerprint == fingerprint
        assert provider_input_item_fingerprint(item) == fingerprint
        assert item.content == content and item.cell_output_source is source
    finally:
        prepared.surface_borrow.close()


def test_cell_payload_read_failure_keeps_identity_quote_and_installed_prefix():
    from io import BytesIO
    from PIL import Image
    from pulsara_agent.llm.input import LLMImagePart
    from pulsara_agent.model_input.contracts import provider_input_item_fingerprint
    from pulsara_agent.ports.terminal_observation import (
        CellOutputSource, CellOutputImageReadFailure, cell_output_canonical_body,
    )
    from tests.support.images import bound_test_image
    from tests.support.round3 import new_test_provider_input_continuity_owner
    from tests.support.model_input import (
        _compile_and_install_append, _prepared_request, _snapshot, _sources, _user,
    )

    data = BytesIO()
    Image.new('RGB', (3, 2), (11, 22, 33)).save(data, 'PNG')
    image = bound_test_image('image/png', data.getvalue(), 3, 2)
    source = CellOutputSource(random_id('cell'), 4, 'log')
    content = (LLMTextPart('before'), image, LLMTextPart('after'))
    original = FrozenProviderInputItem(FrozenProviderInputItemKind.TERMINAL_OBSERVATION,
        random_id('entry'), 1, 'turn:klmmazz67vfgsfsvg6ceqgdsfu', content,
        input_origin=CanonicalInputOriginKind.CELL_OUTPUT, cell_output_source=source)
    failure = CellOutputImageReadFailure(image_ref=image.image_ref, digest=image.content_digest,
        encoded_bytes=len(image.immutable_bytes), media_type=image.media_type,
        width=image.width, height=image.height, reason='暂时无法读取图片：实际读取超时。')
    failed = replace(original, content=(content[0], failure, content[2]))
    assert provider_input_item_fingerprint(failed) == provider_input_item_fingerprint(original)
    assert provider_input_item_fingerprint(replace(failed,
        content=(content[0], replace(failure, reason='图片数据验证失败。'), content[2]))) == provider_input_item_fingerprint(original)
    assert cell_output_canonical_body(failed.content) == cell_output_canonical_body(original.content)
    from pulsara_agent.model_input.lowering import lower_canonical_item
    unsupported = lower_canonical_item(failed, supports_images=False)
    assert unsupported.source is failed
    assert unsupported.message == lower_canonical_item(original, supports_images=False).message
    assert isinstance(unsupported.message.content[3], LLMTextPart)
    assert failure.reason not in unsupported.message.content[3].text

    compiler = StructuredModelInputCompiler()
    owner = new_test_provider_input_continuity_owner()
    _, first = _compile_and_install_append(compiler=compiler, owner=owner,
        request=_prepared_request(_snapshot(failed,
            canonical_expanded_bytes=cell_output_canonical_body(failed.content)[1]), _sources()))
    assert len(first.messages) == 1
    first_parts = first.messages[0].content
    assert first_parts[1] == content[0] and first_parts[-1] == content[2]
    assert first_parts[3] == LLMTextPart(failure.reason)
    assert image.image_ref in first_parts[2].text
    assert first.wire_input_plan.quote.final_wire_visual_image_tokens == 0

    from pulsara_agent.conversation_kernel.compaction.contracts import provider_input_item_canonical_expanded_bytes
    next_item = _user('next', sequence=2)
    recovered = _prepared_request(_snapshot(original, next_item, canonical_expanded_bytes=sum(
        provider_input_item_canonical_expanded_bytes(item) for item in (original, next_item))), _sources())
    _, next_view = _compile_and_install_append(compiler=compiler, owner=owner, request=recovered)
    assert next_view.system_prompt == first.system_prompt and next_view.tools == first.tools
    assert next_view.messages[:len(first.messages)] == first.messages
    assert len(next_view.messages) == 2
    assert all(not isinstance(part, LLMImagePart) for message in next_view.messages for part in message.content)
    cold = compiler.compile(recovered)
    assert sum(isinstance(part, LLMImagePart) for message in cold.messages for part in message.content) == 1
    assert image in cold.messages[0].content
    assert not any(failure.reason in part.text for message in cold.messages for part in message.content if isinstance(part, LLMTextPart))


def _mcp_catalog_collector(tmp_path):
    from tests.support.model_input import _Capability
    return KernelContextSourceCollector(
        workspace_kind="project", workspace_root=tmp_path,
        capability_composer=_Capability(), base_system_prompt="BASE",
        display_timezone=timezone.utc,
    )


def _collect_mcp_catalog(collector, canonical, mcp_owner, *, previous=None,
                         new_context=False, active=False, idle=False, human=False,
                         skill_unavailable=False):
    from pulsara_agent.capability.contracts import CapabilitySourceSnapshotDisposition
    from pulsara_agent.model_input.contracts import CapabilityActivationSubjectKind
    skill = collector.freeze_skill_capability_source_snapshot(
        conversation_scope_kind=canonical.identity.conversation_scope_kind)
    if skill_unavailable:
        # Skill collection can fail independently of the scoped MCP owner.
        from types import SimpleNamespace
        skill = replace(skill, source_snapshot=SimpleNamespace(
            disposition=CapabilitySourceSnapshotDisposition.UNAVAILABLE))
    return collector.collect(
        activation_subject=CapabilityActivationSubjectKind.ROOT_HUMAN_PROMPT if human else None,
        activation_text="", skill_reference_surfaces=(), tool_surface=None,
        canonical_facts=static_canonical_compile_facts(canonical),
        tool_exposure_plan=None, skill_dispatch_view=None, skill_owner_snapshot=skill,
        mcp_owner_snapshot=mcp_owner, previous_state=previous, new_context=new_context,
        active_compaction=active, allow_turn_observations=not idle,
    )


def _mcp_catalog_config(server_id="search", *, enabled=True, runtime_source=None, scope="ROOT_AND_SUBAGENTS"):
    from pulsara_agent.mcp_config import _parse_server
    import sys
    return _parse_server(server_id, {
        "enabled": enabled, "scope_policy": scope,
        "transport": {"type": "stdio", "command": sys.executable},
    }, runtime_source=runtime_source)


def _mcp_catalog_supervisor(tmp_path, *, enabled=True, configs=None):
    from pulsara_agent.conversation_kernel.mcp.supervisor import McpHostSupervisor
    from pulsara_agent.process_credential_boundary import ProcessCredentialBoundary
    config = _mcp_catalog_config(enabled=enabled)
    return McpHostSupervisor(workspace_root=tmp_path, configs=(config,) if configs is None else configs,
                             credential_boundary=ProcessCredentialBoundary())


def test_initial_mcp_catalog_uses_scoped_enabled_public_connections(tmp_path):
    from pulsara_agent.conversation_kernel.context_sources import _mcp_catalog_text, _mcp_enabled_service_names
    from pulsara_agent.mcp_config import (
        LocalConfiguredMcpRuntimeSource, ManagedPackageMcpRuntimeSource,
        McpLocalConfigSourceKind, _parse_server,
    )
    from pulsara_agent.plugins.mcp_adapter import framed_plugin_mcp_server_id
    from tests.support.model_input import _snapshot, _user
    supervisor = _mcp_catalog_supervisor(tmp_path)
    config = supervisor.configs[0]
    plugin = _mcp_catalog_config(
        framed_plugin_mcp_server_id('knowledge-tools', 'search'),
        runtime_source=ManagedPackageMcpRuntimeSource(store_scope_key='user',
            package_owner_key='knowledge-tools', package_install_id=random_id('package')))
    root_only = _parse_server('root-only', {
        'scope_policy': 'ROOT_ONLY',
        'transport': {'type':'stdio', 'command': config.transport.command}})
    disabled = _mcp_catalog_config('disabled', enabled=False)
    internal = _mcp_catalog_config('internal', runtime_source=LocalConfiguredMcpRuntimeSource(
        source_kind=McpLocalConfigSourceKind.HOST_OVERRIDE))
    supervisor = _mcp_catalog_supervisor(tmp_path, configs=(plugin, disabled, internal, root_only, config))
    scope = ModelInputScopeKind.ROOT
    frozen = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=scope)
    sources = _collect_mcp_catalog(_mcp_catalog_collector(tmp_path), _snapshot(_user('search')),
                                   frozen, new_context=True, human=True, skill_unavailable=True)
    catalog = next(c for c in sources.candidates if c.source_kind is ContextSourceKind.MCP_CATALOG)
    assert catalog.channel is ContextChannel.CONTEXT_MESSAGE
    local_only, plugin_name, local_name = _mcp_enabled_service_names(frozen)
    assert local_only == root_only.server_id and local_name == config.server_id
    assert config.server_id in plugin_name and plugin.runtime_source.package_owner_key in plugin_name
    assert catalog.text.index(local_only) < catalog.text.index(plugin_name) < catalog.text.rindex(local_name)
    assert sources.observation_state.skill_catalog is None
    assert ContextSourceKind.SKILL_CATALOG in {c.source_kind for c in sources.candidates}
    assert all(s.status.value != 'READY' for s in frozen.catalog_snapshot.servers)
    assert sources.observation_state.mcp_catalog.catalog_snapshot is frozen.catalog_snapshot
    assert ContextSourceKind.MCP_CATALOG_CHANGES not in {c.source_kind for c in sources.candidates}
    child = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.SUBAGENT)
    child_text = _mcp_catalog_text(child)
    assert _mcp_enabled_service_names(child) == (plugin_name, local_name)
    assert child_text.index(plugin_name) < child_text.rindex(local_name)
    assert local_only not in child_text
    for forbidden in ('disabled', 'internal', 'config_path', 'MCP_CONNECTION', 'stdio', 'knowledge-tools:'):
        assert forbidden not in catalog.text
    assert len([s for s in child.catalog_snapshot.servers if s.connection_target and s.connection_target['server_id'] == 'search']) == 2


@pytest.mark.parametrize('enabled', [False, True])
def test_unknown_mcp_catalog_recovers_honestly_and_accepts_observed_empty(tmp_path, enabled):
    from pulsara_agent.conversation_kernel.context_sources import _mcp_catalog_text
    from tests.support.model_input import _snapshot, _user
    collector = _mcp_catalog_collector(tmp_path)
    canonical = _snapshot(_user('search'))
    initial = _collect_mcp_catalog(collector, canonical, None, new_context=True)
    assert initial.observation_state.mcp_catalog is None
    unknown = next(c.text for c in initial.candidates if c.source_kind is ContextSourceKind.MCP_CATALOG)
    supervisor = _mcp_catalog_supervisor(tmp_path, enabled=enabled)
    frozen = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.ROOT)
    state = replace(initial.observation_state, last_turn_id=canonical.identity.turn_id)
    recovered = _collect_mcp_catalog(collector, canonical, frozen, previous=state, human=True)
    notice, = [c for c in recovered.candidates if c.source_kind is ContextSourceKind.MCP_CATALOG_CHANGES]
    recovery, = json.loads(notice.text)['pulsara_runtime_observation']['body']
    assert "target" not in recovery
    assert _mcp_catalog_text(frozen) != unknown
    assert _mcp_catalog_text(frozen) in recovery['text']
    assert (supervisor.configs[0].server_id in recovery['text']) is enabled
    assert recovered.observation_state.mcp_catalog.catalog_snapshot is frozen.catalog_snapshot
    repeated = _collect_mcp_catalog(collector, canonical, frozen,
        previous=recovered.observation_state, human=True)
    assert ContextSourceKind.MCP_CATALOG_CHANGES not in {c.source_kind for c in repeated.candidates}


def test_catalog_freeze_install_and_later_turn_diff_preserve_prefix(tmp_path):
    from tests.support.model_input import (_snapshot, _user, _prepared_request,
        _compile_and_install_append, _prepare_append_candidate)
    from tests.support.round3 import new_test_provider_input_continuity_owner
    collector = _mcp_catalog_collector(tmp_path)
    supervisor = _mcp_catalog_supervisor(tmp_path)
    frozen = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.ROOT)
    user = _user('search')
    canonical = _snapshot(user)
    initial = _collect_mcp_catalog(collector, canonical, frozen, new_context=True)
    compiler = StructuredModelInputCompiler()
    owner = new_test_provider_input_continuity_owner()
    req = _prepared_request(canonical, initial)
    _, candidate = _prepare_append_candidate(compiler=compiler, owner=owner, request=req)
    owner.register(candidate)
    supervisor.reload_configs((_mcp_catalog_config(enabled=False),))
    later = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.ROOT)
    assert owner.current_view(candidate.scope) is None
    rejection = RuntimeError('installation rejected')
    def reject_install():
        raise rejection
    with pytest.raises(RuntimeError) as caught:
        owner.install(candidate=candidate, execution=object(), before_install=reject_install)
    assert caught.value is rejection
    assert owner.current_view(candidate.scope) is None
    owner.install(candidate=candidate, execution=object())
    first = owner.current_view(candidate.scope)
    assert first.observation_state.mcp_catalog.catalog_snapshot is frozen.catalog_snapshot
    assert [join_text_content(m.content) for m in first.messages[:2]] == [
        next(c.text for c in initial.candidates if c.source_kind is kind)
        for kind in (ContextSourceKind.SKILL_CATALOG, ContextSourceKind.MCP_CATALOG)]
    continued = _collect_mcp_catalog(collector, canonical, later, previous=first.observation_state)
    assert ContextSourceKind.MCP_CATALOG_CHANGES not in {c.source_kind for c in continued.candidates}
    new_turn = random_id('turn')
    next_user = replace(_user('next', sequence=2), source_turn_id=new_turn)
    next_canonical = _snapshot(user, next_user, turn_id=new_turn)
    changed = _collect_mcp_catalog(collector, next_canonical, later, previous=first.observation_state)
    notice, = [c.text for c in changed.candidates if c.source_kind is ContextSourceKind.MCP_CATALOG_CHANGES]
    disabled, = later.catalog_snapshot.servers
    change, = json.loads(notice)['pulsara_runtime_observation']['body']
    assert not disabled.configuration.enabled and change['target'] == disabled.connection_target
    assert ContextSourceKind.MCP_CATALOG not in {c.source_kind for c in changed.candidates}
    # A discarded preview has no effect. A -> B -> A is compared with installed A.
    preview = _collect_mcp_catalog(collector, canonical, later, previous=first.observation_state,
                                   new_context=True, active=True)
    assert preview.observation_state.mcp_catalog.catalog_snapshot is later.catalog_snapshot
    assert owner.current_view(candidate.scope) is first
    aba = _collect_mcp_catalog(collector, next_canonical, frozen, previous=first.observation_state)
    assert ContextSourceKind.MCP_CATALOG_CHANGES not in {c.source_kind for c in aba.candidates}
    _, second = _compile_and_install_append(compiler=compiler, owner=owner,
        request=_prepared_request(next_canonical, changed))
    assert second.system_prompt == first.system_prompt and second.tools == first.tools
    assert second.messages[:len(first.messages)] == first.messages
    assert second.observation_state.mcp_catalog.catalog_snapshot is later.catalog_snapshot
    from pulsara_agent.model_input.contracts import StructuredModelInputCompileError, ModelInputCompileFailureKind
    with pytest.raises(StructuredModelInputCompileError) as conflict:
        _prepare_append_candidate(compiler=compiler, owner=owner,
            request=_prepared_request(next_canonical, initial))
    assert conflict.value.kind is ModelInputCompileFailureKind.CANONICAL_PREFIX_CONFLICT
    assert owner.current_view(candidate.scope) is second


@pytest.mark.parametrize('active', [False, True])
def test_compaction_catalogues_precede_summary_and_reset_comparison(tmp_path, active):
    from pulsara_agent.conversation_kernel.context_sources import build_compaction_context_source
    from tests.support.model_input import _snapshot, _user, _prepared_request
    collector = _mcp_catalog_collector(tmp_path)
    supervisor = _mcp_catalog_supervisor(tmp_path)
    old = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.ROOT)
    supervisor = _mcp_catalog_supervisor(tmp_path, configs=(*supervisor.configs, _mcp_catalog_config('new-service')))
    current = supervisor.freeze_capability_source_snapshot_set(conversation_scope_kind=ModelInputScopeKind.ROOT)
    from pulsara_agent.conversation_kernel.compaction.prompt import (
        build_compaction_snapshot_carrier, freeze_compaction_summary_output)
    from pulsara_agent.conversation_kernel.compaction.contracts import CompactionContinuationMode
    retained = _user('retained request', sequence=2)
    carrier = build_compaction_snapshot_carrier(
        summary=freeze_compaction_summary_output('model handoff summary', maximum_utf8_bytes=100),
        retained_entry_ids=(retained.source_entry_id,), continuation_mode=CompactionContinuationMode.RESUME_ACTIVE_TURN
        if active else CompactionContinuationMode.AWAIT_NEXT_USER,
        active_request_entry_id=retained.source_entry_id if active else None)
    summary = FrozenProviderInputItem(FrozenProviderInputItemKind.CONTEXT_SNAPSHOT,
        None, 1, None, carrier)
    from pulsara_agent.conversation_kernel.compaction.contracts import provider_input_item_canonical_expanded_bytes
    canonical = _snapshot(summary, retained, canonical_expanded_bytes=
        len(carrier.body) + provider_input_item_canonical_expanded_bytes(retained))
    from pulsara_agent.conversation_kernel.context_sources import _mcp_comparison_snapshot
    previous = InstalledObservationState(last_turn_id=canonical.identity.turn_id,
        mcp_catalog=_mcp_comparison_snapshot(None, old))
    sources = _collect_mcp_catalog(collector, canonical, current, previous=previous,
        new_context=True, active=active, idle=not active)
    if active:
        sources = replace(sources, candidates=(*sources.candidates,
            build_compaction_context_source(text='TODO/PCA handoff')))
    compiled = StructuredModelInputCompiler().compile(_prepared_request(canonical, sources))
    text = [join_text_content(m.content) for m in compiled.messages]
    assert text[:2] == [next(c.text for c in sources.candidates if c.source_kind is kind)
                       for kind in (ContextSourceKind.SKILL_CATALOG, ContextSourceKind.MCP_CATALOG)]
    assert all(config.server_id in text[1] for config in supervisor.configs)
    assert text[2].endswith('model handoff summary')
    if active:
        assert text[3] == 'TODO/PCA handoff'
        assert json.loads(text[4])['pulsara_runtime_observation']['source'] == ContextSourceKind.TURN_CONTEXT.value
    else:
        assert len(text) == 4 and text[-1] == 'retained request'
    assert sources.observation_state.mcp_catalog.catalog_snapshot is current.catalog_snapshot
    assert previous.mcp_catalog.catalog_snapshot is old.catalog_snapshot
    next_sources = _collect_mcp_catalog(collector, canonical, current,
        previous=sources.observation_state, human=True)
    assert ContextSourceKind.MCP_CATALOG_CHANGES not in {c.source_kind for c in next_sources.candidates}
