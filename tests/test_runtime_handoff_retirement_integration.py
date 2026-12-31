"""Adopted mid-turn successors through real Host, owners, storage and wires."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import os
import shlex
import sys
from time import monotonic

import pytest

from pulsara_agent.code_mode import CodeModeToolResult
from pulsara_agent.conversation_kernel.compaction.contracts import (
    CompactionDisposition, CompactionTrigger, ResolvedCompactionPolicy,
)
from pulsara_agent.conversation_kernel.compaction.runtime_handoff import (
    HANDOFF_CONTINUATION, PCA_KEYS,
)
from pulsara_agent.conversation_kernel.direct_model import DirectKernelModelPort
from pulsara_agent.conversation_kernel.host import KernelHostCore
from pulsara_agent.conversation_kernel.tool_outputs import PostgresToolOutputReadPort
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import MessageRole, PromptContent, text_part_values
from pulsara_agent.llm.provider_replay import ProviderAssistantReplayCodecKind
from pulsara_agent.model_input.compiler import estimate_runtime_handoff_pca_tokens
from pulsara_agent.model_input.contracts import ModelInputScopeKind
from pulsara_agent.primitives.context import canonical_json_bytes, freeze_json, thaw_json
from pulsara_agent.ports.live_agent_event import TextEndPayload, ToolCallEndPayload
from pulsara_agent.ports.provider_stream import freeze_provider_adapter_completed_replay_payload
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.terminal_process.models import TerminalProcessOrigin, TerminalRequest
from pulsara_agent.tools.builtins.todo import parse_todo_replacement
from pulsara_agent.workspace_identity import HostWorkspaceInput
from tests.support.model_config import test_model_binding, test_model_limits, test_model_runtime
from tests.support.round3 import CallbackScriptedKernelModel
from tests.support.model_stream import _text, _tool_call
from tests.test_stage2_conversation_runner import _CompactionSummaryTransport, _snapshot_carrier


pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def handoff_database(stage2_migrated_postgres_database):
    database = stage2_migrated_postgres_database
    return database.runtime_dsn, database.admin_dsn


def _observations(request):
    from types import SimpleNamespace as NS
    found={}
    for message in request.compiled_input.messages:
        text="".join(text_part_values(message.content))
        if _is_handoff(text):
            found["COMPACTION_RUNTIME_HANDOFF"]=NS(body=text,source_kind=NS(value="COMPACTION_RUNTIME_HANDOFF"))
            continue
        try:
            value=json.loads(text)["pulsara_runtime_observation"]
        except (ValueError,KeyError,TypeError):
            continue
        found[value["source"]]=NS(body=value["body"],source_kind=NS(value=value["source"]))
    return found


def _payload(body):
    return json.loads(body.split("\n", 1)[0])


def _is_handoff(text):
    try:
        payload = _payload(text)
    except ValueError:
        return False
    return isinstance(payload, dict) and {*PCA_KEYS, "todos", "todo_counts"} <= payload.keys()


def _wire_observations(request):
    """Read the actual Chat/Responses serializer output used by preflight."""
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for nested in value.values():
                yield from strings(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from strings(nested)
    found = {}
    for item in request.wire_input_plan.materialization.ordered_input_items:
        for text in strings(thaw_json(item)):
            try:
                value = json.loads(text)
            except (ValueError, TypeError):
                if _is_handoff(text):
                    found["COMPACTION_RUNTIME_HANDOFF"]=text
                continue
            if isinstance(value, dict) and "pulsara_runtime_observation" in value:
                observation = value["pulsara_runtime_observation"]
                found[observation["source"]] = observation["body"]
    return found


def _assert_wire_prefix(before, after):
    installed = before.wire_input_plan.materialization
    following = after.wire_input_plan.materialization
    assert following.root_policy_value == installed.root_policy_value
    assert following.tool_items == installed.tool_items
    assert following.ordered_input_items[:len(installed.ordered_input_items)] == installed.ordered_input_items


async def _eventually(predicate):
    async with asyncio.timeout(20):
        while not predicate():
            await asyncio.sleep(0.005)


async def _finish_agent_work_before_normal_close(core, root):
    # The separately tested close/notification race preserves its original
    # startup exception. These normal-compaction scenarios finish the admitted
    # Work and its real completion delivery before asking for a normal close.
    for child in tuple(core._sessions.values()):
        if child is root:
            continue
        task = child._active_task
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), 20)
    # Idle ROOT intentionally retains best-effort advisory references until a
    # future active turn; they are not an execution/settlement obligation.
    await _eventually(lambda: not root._external_new_turn_accepting
        and (root._active_task is None or root._active_task.done()))


class _HostCompactionModel(CallbackScriptedKernelModel):
    def __init__(self, runtime, *, variant):
        super().__init__(self._stream)
        self._model_runtime = runtime
        self._preparer = DirectKernelModelPort(model_runtime=runtime)
        self.summary_transport = _CompactionSummaryTransport(["Continue the existing work and its targets."] * 2)
        self.variant = variant
        self.session = None
        self.root_calls = []
        self.resources = {}
        self.child_started = asyncio.Event()
        self.child_release = asyncio.Event()
        self.child_calls = 0
        self.todo_before = None
        self.todo_record = None
        self.todo_after_adoption = None
        self.todo_record_after_adoption = None
        self.idle_agent_id = None
        self.todo_arguments = {"items": [
            {"text": f"{index:02d}" + '"' * 500, "status": "in_progress" if index == 0 else "pending"}
            for index in range(10)
        ]}
        # This is the production parser's legal quote-heavy aggregate, not an
        # invalid arbitrary FrozenTodoSnapshot manufactured by the test.
        self.todo_candidate = parse_todo_replacement(self.todo_arguments)

    def preflight_execution(self, request, **kwargs):
        execution = super().preflight_execution(request, **kwargs)
        if self.replay_target_for_resolved_call(request.prepared_call.call).wire_api != "openai_responses":
            return execution
        # The controlled Responses provider supplies exact completed native
        # output items, so production durable-replay admission remains active.
        # Preserve the exact execution object to which the real install permit
        # is bound; only its controlled provider's completed payload changes.
        items = []
        open_once = execution.open_once
        take_completion = execution.take_completed_result_once
        async def open_responses(permit):
            async for event in open_once(permit):
                if isinstance(event, TextEndPayload):
                    items.append(freeze_json({"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": event.final_text}]}))
                elif isinstance(event, ToolCallEndPayload):
                    items.append(freeze_json({"type": "function_call", "call_id": event.tool_call_id,
                        "name": event.tool_name, "arguments": event.arguments_json}))
                yield event
        def take_responses_completion():
            completion = take_completion()
            return replace(completion, replay_payload=freeze_provider_adapter_completed_replay_payload(
                codec_kind=ProviderAssistantReplayCodecKind.RESPONSES_EXACT_OUTPUT_ITEMS,
                ordered_items=tuple(items)))
        execution.open_once = open_responses
        execution.take_completed_result_once = take_responses_completion
        return execution

    def resolve_compaction_summary_call(self, **kwargs):
        call = super().resolve_compaction_summary_call(**kwargs)
        self.summary_transport.binding_id = call.target.transport.binding_id
        resolved = replace(call, target=replace(call.target, transport=self.summary_transport))
        self._model_runtime.register_test_call_override(resolved)
        return resolved

    async def _seed(self, request):
        session = self.session
        self.idle_agent_id = random_id("session")
        def add_idle_agent(*, deadline_monotonic):
            with session.repository._writer_transaction(session._lease.guard, deadline_monotonic=deadline_monotonic) as connection:
                connection.execute("""INSERT INTO pulsara_v3.sessions
                    (id,root_session_id,workspace_id,memory_domain_id,lifecycle,writer_generation,title,model_call_binding,idle_since)
                    SELECT %s,id,workspace_id,memory_domain_id,'OPEN',1,'Retained idle Agent',model_call_binding,now()
                    FROM pulsara_v3.sessions WHERE id=%s""", (self.idle_agent_id, session.session_id))
        await session._io.run(add_idle_agent, deadline_monotonic=monotonic()+30)
        terminal = session._tools._terminal
        owner = session._tools._host_owner_id
        origin = TerminalProcessOrigin(request.turn_id, "ROOT", session.session_id)
        release_path = session.workspace.workspace_root / "release-processes"
        script = f"from pathlib import Path; import time\np=Path({str(release_path)!r})\nwhile not p.exists(): time.sleep(.01)"
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
        running = []
        for _ in range(2):
            result = await asyncio.to_thread(terminal.execute, TerminalRequest(command, yield_time_ms=0),
                owner_host_session_id=owner, origin=origin, decision_deadline_monotonic=monotonic()+30)
            assert result.process_id
            running.append(result.process_id)
        ended = await asyncio.to_thread(terminal.execute,
            TerminalRequest("printf HANDOFF_ENDED_PROCESS", yield_time_ms=1000),
            owner_host_session_id=owner, origin=origin, decision_deadline_monotonic=monotonic()+30)
        assert ended.process_id and ended.exit_code == 0
        cell_started = asyncio.Event()
        cell_release = asyncio.Event()
        async def invoke(_):
            cell_started.set()
            await cell_release.wait()
            return CodeModeToolResult(value={})
        cells = session._code_mode
        active = (await cells.start(source="await tools.read_file({});",
            source_exec_attempt_id=random_id("attempt"), turn_id=request.turn_id,
            snapshot=object(), tool_catalog={"decide": {}, "read_file": {}}, invoke=invoke,
            decision_available=False)).cell_id
        await asyncio.wait_for(cell_started.wait(), 10)
        self.resources.update(running=running, ended=ended.process_id,
            active=active, cell_release=cell_release, release_path=release_path,
            process_states={key: terminal.process_registry._states[key] for key in running},
            active_cell_owner=cells._cells[active])
        if self.variant == "large_todo":
            self._seed_todo(request)

    def _seed_todo(self, request):
        owner = self.session._tools.current_work_owner
        prepared = owner.prepare_replace(scope_kind=ModelInputScopeKind.ROOT,
            exact_turn_id=request.turn_id, attempt_id=random_id("attempt"),
            proposed_result_entry_id=random_id("entry"), candidate=self.todo_candidate,)
        owner.commit(prepared)
        self.todo_record = owner._root
        self.todo_before = owner.freeze_compaction_handoff(scope_kind=ModelInputScopeKind.ROOT)

    async def _stream(self, request):
        if request.session_id != self.session.session_id:
            self.child_calls += 1
            self.child_started.set()
            await self.child_release.wait()
            for event in _text("text:child", "CHILD_EXISTING_WORK_FINISHED"):
                yield event
            return
        self.root_calls.append(request)
        index = len(self.root_calls)
        if index == 1 and self.variant == "large_todo":
            events = _tool_call("exec_cell", "call:existing-agent", {"code": 'console.log(await tools.run_agent([{"work_title":"Existing Work","instruction": "Keep this existing Work active."}]));'})
        elif index == (2 if self.variant == "large_todo" else 1):
            if self.variant == "large_todo":
                await asyncio.wait_for(self.child_started.wait(), 20)
                await self._seed(request)
            if self.variant == "todo_only":
                self._seed_todo(request)
            events = _text("text:large", "accepted pre-compaction material " + "a" * 1_000_000)
            events += _tool_call("read_file", "call:trigger", {"target": {"kind": "PATH", "path": "input.txt"}})
        elif index == (3 if self.variant == "large_todo" else 2):
            if self.variant in {"large_todo", "todo_only"}:
                self.todo_record_after_adoption = self.session._tools.current_work_owner._root
                self.todo_after_adoption = self.session._tools.current_work_owner.freeze_compaction_handoff(
                    scope_kind=ModelInputScopeKind.ROOT)
            if self.variant == "plan":
                events = _tool_call("write_file", "call:denied-write", {
                    "target": {"kind": "PATH", "path": "must-not-exist.txt"}, "content": "forbidden"})
            elif self.variant == "large_todo":
                events = _tool_call("query_cells", "call:query-original-cells", {})
            else:
                events = _tool_call("read_file", "call:post-successor-read", {"target": {"kind": "PATH", "path": "input.txt"}})
        else:
            events = _text("text:finished", "HOST_HANDOFF_FINISHED")
        for event in events:
            yield event


@pytest.mark.parametrize("wire", ["openai_chat_completions", "openai_responses"])
@pytest.mark.parametrize("variant", ["large_todo", "todo_only", "empty", "plan"])
def test_real_host_adopts_midturn_handoff_and_sends_exact_owner_state(tmp_path, monkeypatch, handoff_database, wire, variant, record_property):
    import pulsara_agent.conversation_kernel.host as host_module
    runtime_dsn, _ = handoff_database
    monkeypatch.setenv("PULSARA_HOME", os.fspath(tmp_path / "home"))
    (tmp_path / "input.txt").write_text("real read-only input", encoding="utf-8")
    runtime = test_model_runtime(model_id="test-pro", wire_api=wire, postgres_dsn=runtime_dsn,
        limits=test_model_limits(total_context_tokens=360_000, max_input_tokens=330_000,
            max_output_tokens=1000, default_output_tokens=1000, input_safety_margin_tokens=0))
    model = _HostCompactionModel(runtime, variant=variant)
    monkeypatch.setattr(host_module, "DirectKernelModelPort", lambda **_: model)
    monkeypatch.setattr(host_module.LocalMcpManagementService, "load_configs", lambda *_, **__: ())

    async def scenario():
        core = KernelHostCore.production(model_runtime=runtime)
        session = await core.open_session(HostWorkspaceInput(workspace_kind="project", workspace_root=tmp_path,
            trust_workspace_mcp_config=False))
        model.session = session
        outcomes = []
        frozen_sources = []
        try:
            assert await session.attach_controller("handoff-integration")
            await session.update_model_call_binding(test_model_binding(runtime))
            from tests.test_conversation_fork import turn
            turn(session.repository, session._lease.guard, "earlier interaction", answer="earlier settled history " + "h" * 60_000)
            session._compaction.policy = ResolvedCompactionPolicy(auto_trigger_ratio=.85,

            )
            execute = session._runner.compaction.execute_active
            async def record(**kwargs):
                result = await execute(**kwargs)
                outcomes.append((kwargs["trigger"], result.outcome))
                return result
            session._runner.compaction.execute_active = record
            freeze_source = session._runner.compaction._freeze_compaction_runtime_source
            async def record_source(**kwargs):
                value = await freeze_source(**kwargs)
                frozen_sources.append(value[0])
                return value
            session._runner.compaction._freeze_compaction_runtime_source = record_source
            if variant == "plan":
                entered = await session.enter_plan(command_id=random_id("command"),
                    resume_permission_mode=PermissionMode.BYPASS_PERMISSIONS)
                assert entered.status == "SUCCEEDED"
            result = await asyncio.wait_for(session.run_turn(PromptContent.text("p" * 40_000),
                command_id=random_id("command"), requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS), 90)
            assert result.final_text == "HOST_HANDOFF_FINISHED"
            assert outcomes[0][1].disposition is CompactionDisposition.COMPACTED
            assert sum(outcome.disposition is CompactionDisposition.COMPACTED for _, outcome in outcomes) == 1
            assert all(trigger is CompactionTrigger.MID_TURN_FOLLOWUP and outcome.target_turn_id == result.turn_id for trigger, outcome in outcomes)
            assert all(outcome.disposition is CompactionDisposition.NOT_NEEDED for _, outcome in outcomes[1:])
            assert len(model.summary_transport.contexts) == len(outcomes)
            assert any(
                "earlier settled history" in text
                for message in model.summary_transport.contexts[0].messages
                for text in text_part_values(message.content)
            )
            successor_index = 2 if variant == "large_todo" else 1
            successor = model.root_calls[successor_index]
            assert _snapshot_carrier(session.repository, successor.session_id).continuation_mode.value == "RESUME_ACTIVE_TURN"
            observations = _observations(successor)
            wire_observations = _wire_observations(successor)
            record_property("wire", wire)
            record_property("variant", variant)
            handoff = observations.get("COMPACTION_RUNTIME_HANDOFF")
            turn_context = observations["TURN_CONTEXT"].body
            assert wire_observations["TURN_CONTEXT"] == turn_context
            environment = "\n".join(part["text"] for part in turn_context)
            assert session.workspace.workspace_kind in environment
            assert str(tmp_path.resolve()) in environment
            assert session._context_sources._timezone_name in environment
            assert "code_cells" not in environment
            if variant in {"large_todo", "todo_only"}:
                # Inspect at the first post-adoption call, before ordinary turn
                # completion legitimately settles the live TODO state.
                assert model.todo_record_after_adoption is model.todo_record
                assert model.todo_after_adoption == model.todo_before
                assert handoff is not None
                payload = _payload(handoff.body)
                assert payload["todos"] == model.todo_arguments["items"]
                assert payload["todo_counts"] == {"pending": 9, "in_progress": 1, "completed": 0, "total": 10}
                assert handoff.body == frozen_sources[0].text
                assert "omitted" not in payload
                _, continuation = handoff.body.split("\n", 1)
                # All active entries fit, so only the owner's normal continuation applies.
                assert continuation == HANDOFF_CONTINUATION
                pca = canonical_json_bytes({key: payload[key] for key in PCA_KEYS}).decode() + "\n" + continuation
                assert estimate_runtime_handoff_pca_tokens(pca) <= 3200
                assert estimate_runtime_handoff_pca_tokens(handoff.body) > 3200
                assert wire_observations["COMPACTION_RUNTIME_HANDOFF"] == handoff.body
                record_property("pca_tokens", estimate_runtime_handoff_pca_tokens(pca))
                record_property("full_handoff_tokens", estimate_runtime_handoff_pca_tokens(handoff.body))
                record_property("actual_wire_handoff_body", wire_observations["COMPACTION_RUNTIME_HANDOFF"])
            if variant == "large_todo":
                for process_id, process_owner in model.resources["process_states"].items():
                    assert session._tools._terminal.process_registry._states[process_id] is process_owner
                    assert process_owner.process.poll() is None
                assert session._code_mode._cells[model.resources["active"]] is model.resources["active_cell_owner"]
                assert model.child_calls == 1 and not model.child_release.is_set()
                record_property("background_owners_unchanged", True)
                record_property("current_work_owner_and_snapshot_unchanged", True)
                assert {row["target"]["process_id"] for row in payload["terminal_processes"]} == set(model.resources["running"])
                assert model.resources["ended"] not in handoff.body
                assert "terminal_monitors" not in payload
                assert {row["target"]["cell_id"] for row in payload["code_cells"]} == {model.resources["active"]}
                assert model.idle_agent_id not in handoff.body
                assert len(payload["agents"]) == 1 and payload["agents"][0]["current_work"]["kind"] == "WORK"
                # UI reads and precise stop retain the existing object identity.
                assert any(row["cell_id"] == model.resources["active"] for row in session.code_mode_cells())
                command = random_id("command")
                admission_deadline = session.control_admission_deadline_ms()
                stopped = await session.request_stop_code_mode_cell(command_id=command,
                    admission_deadline_ms=admission_deadline,
                    expected_session_id=session.session_id, expected_host_session_id=session.host_session_id,
                    cell_id=model.resources["active"])
                if stopped.status == "PENDING":
                    async with asyncio.timeout(10):
                        while stopped.status == "PENDING":
                            await asyncio.sleep(.005)
                            stopped = await session.request_stop_code_mode_cell(command_id=command,
                                admission_deadline_ms=admission_deadline, expected_session_id=session.session_id,
                                expected_host_session_id=session.host_session_id, cell_id=model.resources["active"])
                assert stopped.status == "SUCCEEDED" and stopped.user_control.cell.cell_id == model.resources["active"]
                assert session._code_mode.capture_cell(model.resources["active"]).state == "terminated"
            elif variant == "todo_only":
                assert all(payload[key] == [] for key in PCA_KEYS)
            else:
                assert handoff is None
                assert "COMPACTION_RUNTIME_HANDOFF" not in wire_observations
                assert frozen_sources and all(source is None for source in frozen_sources)
                if variant == "plan":
                    assert wire_observations["PLAN_MODE"] == observations["PLAN_MODE"].body
                    assert PermissionMode.READ_ONLY.value in environment
                    assert not (tmp_path / "must-not-exist.txt").exists()
                    (denied,) = [
                        message for message in model.root_calls[successor_index + 1].compiled_input.messages
                        if message.role is MessageRole.TOOL_RESULT and message.tool_call_id == "call:denied-write"
                    ]
                    from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
                    with session.repository.connection_provider.connection(lane=PostgresConnectionLane.INSPECTOR,
                            deadline_monotonic=monotonic()+5) as connection:
                        ((state, origin, attempt, entry_id),) = connection.execute(
                            """SELECT result_state, result_origin_kind, attempt_id, result_entry_id
                               FROM pulsara_v3.tool_results WHERE session_id=%s AND tool_call_id=%s""",
                            (session.session_id, denied.tool_call_id),
                        ).fetchall()
                    assert (state, origin, attempt) == ("PERMISSION_DENIED", "POLICY_NO_ATTEMPT", None)
                    source = PostgresToolOutputReadPort(
                        session.repository.connection_provider,
                        session_id=session.session_id, workspace_id=session.workspace.workspace_key,
                    ).read_result({"kind": "SESSION_ENTRY", "entry_id": entry_id})
                    assert source.source_tool_name == "write_file"
                    assert source.value["meta"]["status"] == "ERROR"
                    delivered = "".join(text_part_values(denied.content))
                    assert entry_id in delivered
                    assert source.value["content"][0]["value"] in delivered
                    assert {"query_agents", "query_cells"} <= {tool.name for tool in successor.compiled_input.tools}
                else:
                    assert "PLAN_MODE" not in wire_observations
                    assert PermissionMode.BYPASS_PERMISSIONS.value in environment
            # The first suffix after adoption keeps the successor's installed
            # SYSTEM/tools and its entire messages prefix, across actual calls.
            following = model.root_calls[successor_index + 1].compiled_input
            installed = successor.compiled_input
            assert following.system_prompt == installed.system_prompt
            assert following.tools == installed.tools
            assert following.messages[:len(installed.messages)] == installed.messages
            _assert_wire_prefix(successor, model.root_calls[successor_index+1])
            if variant == "large_todo":
                before, after = model.root_calls[:2]
                assert before.compiled_input.system_prompt == after.compiled_input.system_prompt
                assert before.compiled_input.tools == after.compiled_input.tools
                assert after.compiled_input.messages[:len(before.compiled_input.messages)] == before.compiled_input.messages
                _assert_wire_prefix(before, after)
        finally:
            if model.resources:
                model.resources["cell_release"].set()
                model.resources["release_path"].touch()
            model.child_release.set()
            try:
                await _finish_agent_work_before_normal_close(core, session)
            finally:
                await core.shutdown()
    asyncio.run(scenario())


class _SubagentCompactionModel(_HostCompactionModel):
    def __init__(self, runtime):
        super().__init__(runtime, variant="subagent")
        self.core = None
        self.calls_by_session = {}
        self.sibling_ready = asyncio.Event()
        self.target_finished = asyncio.Event()
        self.target_id = None
        self.sibling_id = None
        self.target_requests = []
        self.scoped_resources = {}
        self.compactions = []

    async def _process_for(self, session, request):
        path = self.session.workspace.workspace_root / "release-scoped-processes"
        script = f"from pathlib import Path; import time\np=Path({str(path)!r})\nwhile not p.exists(): time.sleep(.01)"
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
        is_root = session is self.session
        process = await asyncio.to_thread(session._tools._terminal.execute,
            TerminalRequest(command, yield_time_ms=0), owner_host_session_id=session._tools._terminal_owner_id,
            origin=TerminalProcessOrigin(request.turn_id, "ROOT" if is_root else "SUBAGENT", session.session_id),
            decision_deadline_monotonic=monotonic()+30)
        assert process.process_id
        self.scoped_resources[session.session_id] = (process.process_id, request.turn_id)

    async def _stream(self, request):
        index = self.calls_by_session.get(request.session_id, 0) + 1
        self.calls_by_session[request.session_id] = index
        root = request.session_id == self.session.session_id
        if root:
            if index == 1:
                events = _tool_call("exec_cell", "call:sibling", {"code": 'console.log(await tools.run_agent([{"work_title":"Other Work","instruction": "OTHER_WORK: remain active until released."}]));'})
            elif index == 2:
                await asyncio.wait_for(self.sibling_ready.wait(), 20)
                await self._process_for(self.session, request)
                events = _tool_call("exec_cell", "call:compact-child", {"code": 'console.log(await tools.run_agent([{"work_title":"Current Work","instruction": "CURRENT_WORK: inspect with mid-turn compaction."}]));'})
            else:
                await asyncio.wait_for(self.target_finished.wait(), 60)
                events = _text("text:root-finished", "ROOT_SCOPE_FINISHED")
        elif self.sibling_id is None or request.session_id == self.sibling_id:
            self.sibling_id = request.session_id
            sibling = self.core._live_agent_session(request.session_id)
            await self._process_for(sibling, request)
            self.sibling_ready.set()
            await self.child_release.wait()
            events = _text("text:sibling-finished", "SIBLING_FINISHED")
        else:
            self.target_id = request.session_id
            self.target_requests.append(request)
            if index == 1:
                target = self.core._live_agent_session(request.session_id)
                await self._process_for(target, request)
                target._compaction.policy = ResolvedCompactionPolicy(auto_trigger_ratio=.75, maximum_retained_tool_groups=1,
                    )
                execute = target._runner.compaction.execute_active
                async def record(**kwargs):
                    result = await execute(**kwargs)
                    self.compactions.append((kwargs["trigger"], result.outcome))
                    return result
                target._runner.compaction.execute_active = record
                events = _text("text:child-large", "accepted child context " + "a" * 1_080_000)
                events += _tool_call("read_file", "call:child-trigger", {"target": {"kind": "PATH", "path": "input.txt"}})
            elif index in (2, 3):
                events = _tool_call("query_processes", f"call:child-query-{index}", {})
            else:
                self.target_finished.set()
                events = _text("text:target-finished", "CURRENT_WORK_FINISHED")
        for event in events:
            yield event


@pytest.mark.parametrize("wire", ["openai_chat_completions", "openai_responses"])
def test_real_subagent_work_compaction_excludes_foreign_session_processes(tmp_path, monkeypatch, handoff_database, wire, record_property):
    import pulsara_agent.conversation_kernel.host as host_module
    runtime_dsn, _ = handoff_database
    monkeypatch.setenv("PULSARA_HOME", os.fspath(tmp_path / "home"))
    (tmp_path / "input.txt").write_text("child scoped input", encoding="utf-8")
    runtime = test_model_runtime(model_id="test-pro", wire_api=wire, postgres_dsn=runtime_dsn,
        limits=test_model_limits(total_context_tokens=360_000, max_input_tokens=330_000,
            max_output_tokens=1000, default_output_tokens=1000, input_safety_margin_tokens=0))
    model = _SubagentCompactionModel(runtime)
    monkeypatch.setattr(host_module, "DirectKernelModelPort", lambda **_: model)
    monkeypatch.setattr(host_module.LocalMcpManagementService, "load_configs", lambda *_, **__: ())

    async def scenario():
        core = KernelHostCore.production(model_runtime=runtime)
        model.core = core
        root = await core.open_session(HostWorkspaceInput(workspace_kind="project", workspace_root=tmp_path,
            trust_workspace_mcp_config=False))
        model.session = root
        try:
            await root.update_model_call_binding(test_model_binding(runtime))
            result = await asyncio.wait_for(root.run_turn(PromptContent.text("Delegate two independent investigations"),
                command_id=random_id("command"), requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS), 90)
            assert result.final_text == "ROOT_SCOPE_FINISHED"
            assert [outcome.disposition for _, outcome in model.compactions] == [CompactionDisposition.NOT_NEEDED, CompactionDisposition.COMPACTED]
            trigger, outcome = model.compactions[1]
            assert trigger is CompactionTrigger.MID_TURN_FOLLOWUP
            assert outcome.disposition is CompactionDisposition.COMPACTED
            assert len(model.summary_transport.contexts) == 2
            assert model.summary_transport.contexts[0].messages[-1].content != model.summary_transport.contexts[1].messages[-1].content
            assert any(
                "accepted child context" in text
                for message in model.summary_transport.contexts[0].messages
                for text in text_part_values(message.content)
            )
            successor, following = model.target_requests[2:4]
            assert _snapshot_carrier(core._live_agent_session(model.target_id).repository, successor.session_id).continuation_mode.value == "RESUME_ACTIVE_TURN"
            assert successor.session_id == model.target_id and successor.turn_id == model.target_requests[0].turn_id
            handoff = _observations(successor)["COMPACTION_RUNTIME_HANDOFF"]
            payload = _payload(handoff.body)
            assert _wire_observations(successor)["COMPACTION_RUNTIME_HANDOFF"] == handoff.body
            record_property("wire", wire)
            record_property("actual_wire_handoff_body", handoff.body)
            process_id, work_turn_id = model.scoped_resources[model.target_id]
            assert work_turn_id == successor.turn_id
            assert payload["terminal_processes"] == [{"target": {"kind": "PROCESS", "process_id": process_id}, "status": "running"}]
            assert "terminal_monitors" not in payload
            assert payload["code_cells"] == []
            assert [row["agent"] for row in payload["agents"]] == [
                {"kind": "AGENT", "agent_id": model.target_id},
            ]
            assert payload["agents"][0]["current_work"]["kind"] == "WORK"
            assert payload["agents"][0]["queued_count"] == 0
            assert len(model.scoped_resources) == 3
            for session_id, (foreign_process, _) in model.scoped_resources.items():
                if session_id != model.target_id:
                    assert foreign_process not in handoff.body
            assert not {"query_cells", "exec_cell", "manage_cell"} & {tool.name for tool in successor.compiled_input.tools}
            assert following.compiled_input.system_prompt == successor.compiled_input.system_prompt
            assert following.compiled_input.tools == successor.compiled_input.tools
            assert following.compiled_input.messages[:len(successor.compiled_input.messages)] == successor.compiled_input.messages
            _assert_wire_prefix(successor, following)
            rendered = "\n".join(text for message in following.compiled_input.messages for text in text_part_values(message.content))
            assert process_id in rendered
            assert len([call for call in model.target_requests if call.model_call_index == 1]) == 1
        finally:
            model.child_release.set()
            (tmp_path / "release-scoped-processes").touch()
            try:
                await _finish_agent_work_before_normal_close(core, root)
            finally:
                await core.shutdown()
    asyncio.run(scenario())
