"""One sealed Computer Use binding from real Cell admission to stored business values."""

import asyncio
import base64
import json
from dataclasses import replace
from io import BytesIO
from time import monotonic

from PIL import Image
import pytest

from pulsara_agent.capability.builtin_catalog import script_api_catalog_entry
from pulsara_agent.code_mode import CodeModeHost, CodeModeInvocation
from pulsara_agent.computer_use.runtime import ComputerRuntime
from pulsara_agent.computer_use.schema import COMPUTER_METHODS
from pulsara_agent.conversation_kernel.tool_contracts import KernelToolAuthorizationKind
from pulsara_agent.conversation_kernel.tool_execution import (
    ToolBatchExecutor,
    _tool_effect_class,
)
from pulsara_agent.conversation_kernel.tool_invocations import (
    ToolInvocationSourceKind,
    current_code_invocation,
    current_tool_invocation,
)
from pulsara_agent.conversation_kernel.tool_runtime import (
    DirectKernelToolPort,
    _physical_effect_class,
)
from pulsara_agent.hooks.contracts import GateDecision
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import LLMImagePart, LLMTextPart, PromptContent
from pulsara_agent.ports.tool_execution import ToolInvocationOwnerKind
from pulsara_agent.primitives.context import thaw_json
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from tests.dogfood.run_kernel_image_input_dogfood import wire_images
from tests.support.round3 import (
    CallbackScriptedKernelModel,
    prepare_test_direct_tool_surface,
)
from tests.test_agent_code_mode_execution import _settled_formal_records
from tests.test_code_mode_entry_admission import _permission, _port, _source
from tests.test_hardcut_image_assets import _image
from tests.test_round4_plan_host import _open_test_session, _text, _tool_call

BYPASS = PermissionMode.BYPASS_PERMISSIONS


def test_sealed_computer_binding_rejects_forged_source_foreign_owner_and_native_borrow(
    tmp_path,
):
    async def scenario():
        port, foreign = _port(tmp_path), _port(tmp_path)
        with pytest.raises(RuntimeError):
            port.bind_computer_port(ComputerRuntime(session_id=random_id("session")))
        host = CodeModeHost()
        port.bind_code_mode_port(host)
        root = prepare_test_direct_tool_surface(port, effective_permission_mode=BYPASS)
        directory = port.freeze_code_mode_tool_directory(
            root, effective_permission_mode=BYPASS
        )
        entry = script_api_catalog_entry("computer")
        assert not entry.descriptor.is_model_callable
        assert entry.availability_requirement.allowed_invocation_owners == (
            ToolInvocationOwnerKind.HOST_MAIN_RUN,
        )
        (spec,) = (item for item in directory.tool_specs if item.name == "computer")
        assert (
            tuple(thaw_json(spec.parameters)["properties"]["method"]["enum"])
            == COMPUTER_METHODS
        )
        assert (
            directory.binding("computer").execution_policy.catalog_entry_fingerprint
            == entry.entry_fingerprint
        )
        with pytest.raises(RuntimeError):
            port.bind_computer_port(port._computer)
        cell_id = random_id("cell")
        with pytest.raises(RuntimeError):
            foreign.borrow_code_mode_surface(directory, cell_id=cell_id)
        cell = port.borrow_code_mode_surface(directory, cell_id=cell_id)
        native = port.borrow_tool_surface(root)
        arguments = {"method": "status", "args": []}
        source = _source("computer", arguments)
        forged = CodeModeInvocation(
            cell_id, 1, "computer", arguments, object(), source.source_exec_attempt_id
        )
        source_token = current_tool_invocation.set(source)
        invocation_token = current_code_invocation.set(forged)
        try:
            for borrow in (cell, native):
                prepared = port.prepare_resolved_invocation(
                    tool_name="computer", arguments=arguments, surface_borrow=borrow
                )
                assert (
                    prepared.authorization.kind
                    is KernelToolAuthorizationKind.TOOL_UNAVAILABLE
                )
                result = await port.authorize(
                    tool_name="computer",
                    arguments=arguments,
                    tool_call_id=source.invocation_id,
                    turn_id=source.turn_id,
                    assistant_entry_id=None,
                    permission_snapshot=_permission(),
                    surface_borrow=borrow,
                    memory_context=None,
                )
                assert result.kind is KernelToolAuthorizationKind.TOOL_UNAVAILABLE
        finally:
            current_code_invocation.reset(invocation_token)
            current_tool_invocation.reset(source_token)
            cell.close()
            native.close()
            await host.aclose()
            await port.aclose()
            await foreign.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "method, expected",
    [
        ("pixels", "read_only"),
        ("waitFor", "read_only"),
        ("select", "bounded_write"),
        ("click", "unknown_effect"),
        ("launch", "unknown_effect"),
        ("releaseAll", "unknown_effect"),
    ],
)
def test_physical_effects_follow_the_validated_method(method, expected):
    arguments = {"method": method}
    assert _physical_effect_class("computer", arguments) == expected
    assert _tool_effect_class("computer", arguments) == expected


@pytest.mark.postgres
def test_offline_real_cell_uses_existing_permission_hooks_and_canonical_results(
    tmp_path,
    monkeypatch,
    stage2_migrated_postgres_database,
):
    # This Host has no desktop connection. status remains useful, while private
    # queries, invalid arguments and a blocked selection have distinct outcomes.
    code = """
const status = await computer.status();
const failures = [];
const invalidOptions = {extra: true};
for (const request of [
  () => computer.apps(),
  () => computer.status(invalidOptions),
  () => computer.select("Fixture")
]) {
  try { await request(); } catch (e) {
    failures.push({code:e.code, message:e.message, value:e.result});
  }
}
return JSON.stringify({status, failures, invalidField:Object.keys(invalidOptions)[0]});
"""
    block_reason = tmp_path.name
    hooks, rejected_modes, rejected_copies, failed_selections = [], [], [], []
    original_pre = ToolBatchExecutor._dispatch_pre_tool
    original_post = ToolBatchExecutor._dispatch_post_tool
    original_authorize = DirectKernelToolPort.authorize
    original_failed = DirectKernelToolPort.computer_select_failed

    async def pre(executor, **kwargs):
        outcome, causal = await original_pre(executor, **kwargs)
        prepared = kwargs["prepared"]
        if prepared.requested_tool_name == "computer":
            method = thaw_json(prepared.resolved_arguments)["method"]
            hooks.append(("pre", method))
            if method == "select":
                outcome = replace(
                    outcome,
                    decision=GateDecision.BLOCK,
                    reason=block_reason,
                )
        return outcome, causal

    async def post(executor, **kwargs):
        await original_post(executor, **kwargs)
        prepared = kwargs["prepared"]
        if prepared.requested_tool_name == "computer":
            hooks.append(("post", thaw_json(prepared.resolved_arguments)["method"]))

    async def authorize(port, **kwargs):
        if (
            kwargs["tool_name"] == "computer"
            and kwargs["arguments"]["method"] == "status"
        ):
            # Even an equal copy does not own the guest's pending request.
            token = current_code_invocation.set(replace(current_code_invocation.get()))
            try:
                denial = await original_authorize(port, **kwargs)
                rejected_copies.append(denial.kind)
            finally:
                current_code_invocation.reset(token)
            # Exercise each downgraded policy with the very same pending Cell.
            for mode in PermissionMode:
                if mode is not BYPASS:
                    denial = await original_authorize(
                        port, **{**kwargs, "permission_snapshot": _permission(mode)}
                    )
                    rejected_modes.append((mode, denial.kind))
        return await original_authorize(port, **kwargs)

    def selection_failed(port, cell_id):
        failed_selections.append(cell_id)
        original_failed(port, cell_id)

    async def stream(request):
        events = (
            _tool_call("exec_cell", random_id("call"), {"code": code, "yield_time_ms": 0})
            if len(model.requests) == 1
            else _text("done")
        )
        for event in events:
            yield event

    model = CallbackScriptedKernelModel(stream)

    async def scenario():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(ToolBatchExecutor, "_dispatch_pre_tool", pre)
        monkeypatch.setattr(ToolBatchExecutor, "_dispatch_post_tool", post)
        monkeypatch.setattr(DirectKernelToolPort, "authorize", authorize)
        monkeypatch.setattr(
            DirectKernelToolPort, "computer_select_failed", selection_failed
        )
        core, session = await _open_test_session(
            tmp_path=tmp_path,
            model=model,
            monkeypatch=monkeypatch,
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
        )
        try:
            await session.run_turn(
                PromptContent.text("Inspect desktop availability"),
                requested_permission_mode=BYPASS,
            )
            records = await _settled_formal_records(session, expected=1)
            assert len(records) == 1 and records[0]["kind"] == "return", records
            observed = json.loads(records[0]["text"])
            status = observed["status"]
            assert set(status) == {"meta", "content"}
            assert status["meta"]["status"] == "SUCCESS"
            assert status["meta"]["connected"] is False
            assert status["meta"]["held"] == []
            offline, invalid, blocked = observed["failures"]
            for failure in (offline, invalid, blocked):
                assert failure["value"]["meta"]["status"] == "ERROR"
                assert failure["message"] == failure["value"]["content"][0]["value"]
            assert invalid["code"] == "INVALID_ARGUMENTS"
            assert observed["invalidField"] in invalid["message"]
            assert (
                blocked["code"] == "PERMISSION_DENIED"
                and blocked["message"] == block_reason
            )
            assert rejected_modes == [
                (mode, KernelToolAuthorizationKind.PERMISSION_DENIED)
                for mode in PermissionMode
                if mode is not BYPASS
            ]
            assert rejected_copies == [KernelToolAuthorizationKind.TOOL_UNAVAILABLE]
            assert hooks == [
                ("pre", "status"),
                ("post", "status"),
                ("pre", "apps"),
                ("post", "apps"),
                ("post", "status"),
                ("pre", "select"),
                ("post", "select"),
            ]
            assert len(failed_selections) == 1
            inputs = [request.compiled_input for request in model.requests]
            assert "computer" not in {item.name for item in inputs[0].tools}
            for previous, current in zip(inputs, inputs[1:]):
                assert (
                    current.tools == previous.tools
                    and current.system_prompt == previous.system_prompt
                )
                assert current.messages[: len(previous.messages)] == previous.messages
            with session.repository.connection_provider.connection(
                lane=PostgresConnectionLane.INSPECTOR,
                deadline_monotonic=monotonic() + 10,
            ) as connection:
                rows = connection.execute(
                    """SELECT i.source_kind, i.source_exec_attempt_id, i.call_sequence, r.attempt_id, r.result_state
                       FROM pulsara_v3.tool_invocations AS i
                       JOIN pulsara_v3.tool_results AS r ON i.id=r.invocation_id AND i.session_id=r.session_id
                       WHERE i.session_id=%s AND i.tool_name='computer' ORDER BY i.call_sequence""",
                    (session.session_id,),
                ).fetchall()
            assert len({row[1] for row in rows}) == 1
            assert all(
                row[0] == ToolInvocationSourceKind.CODE_MODE_CALL.value and row[1]
                for row in rows
            )
            assert [row[2] for row in rows] == [1, 2, 3, 4]
            assert [row[3] is not None for row in rows] == [True, True, False, False]
            assert [row[4] for row in rows] == [
                "SUCCESS",
                offline["code"],
                invalid["code"],
                blocked["code"],
            ]
        finally:
            await core.shutdown()

    asyncio.run(scenario())


class _Desktop:
    """Simulate the private native endpoint, keeping all Kernel owners live."""

    def __init__(self, partial):
        self.partial = partial
        self.png = _image().immutable_bytes
        self.encoded = base64.b64encode(self.png).decode("ascii")
        self.app = {
            "name": "Fixture",
            "path": "/Applications/Fixture.app",
            "platformId": "org.example.fixture",
            "dev": "1",
            "ino": "2",
            "executablePath": "/Applications/Fixture.app/Contents/MacOS/Fixture",
            "executableDev": "1",
            "executableIno": "3",
        }
        self.instance = {
            "app": self.app,
            "pid": 123,
            "startSeconds": 45,
            "startMicros": 1,
        }
        self.bounds = {"x": 0, "y": 0, "width": 7, "height": 5}
        self.calls = []
        self.human_turns = []
        self.idle = []

    def desktop_idle(self, session_id):
        self.idle.append(session_id)

    def human_turn_started(self, session_id):
        self.human_turns.append(session_id)

    def subscribe_stop(self, callback):
        return lambda: None

    async def request(self, *, session_id, cell_id, call_id, method, data, **kwargs):
        self.calls.append((session_id, cell_id, method, data))
        listing = {"ok": True, "complete": True, "issues": []}
        if method == "apps":
            return {
                **listing,
                "apps": [{"app": self.app, "instances": [self.instance]}],
            }
        if method == "windows":
            self.window = {"observationId": data["observationId"], "index": 1}
            return {
                **listing,
                "windows": [
                    {
                        "ref": self.window,
                        "title": "Window",
                        "bounds": self.bounds,
                        "unit": "point",
                        "visible": True,
                        "minimized": False,
                        "onCurrentDesktop": True,
                        "foreground": True,
                        "modal": False,
                        "parent": None,
                    }
                ],
            }
        if method == "observe":
            return {
                **listing,
                "nodes": [{
                    "index": 1, "parent": None, "window": self.window, "role": "window",
                    "name": "Window", "state": {}, "bounds": self.bounds,
                }],
                "focusedWindow": self.window,
                "focusedIndex": None,
                "frame": {"width": 7, "height": 5, "region": self.bounds},
                "pngBase64": self.encoded,
            }
        if method in ("click", "releaseAll"):
            interrupted = method == "click" and self.partial
            return {
                "ok": not interrupted,
                **(
                    {
                        "error": {
                            "code": "interrupted",
                            "message": "Button press interrupted.",
                        }
                    }
                    if interrupted
                    else {}
                ),
                "held": [],
                "effect": {
                    "dispatch": "partial" if interrupted else "sent",
                    "via": "direct",
                    "foregroundChanged": False,
                    "pointerMoved": False,
                },
            }
        if method in ("forget", "closeSession"):
            return {"ok": True}
        raise AssertionError(method)


@pytest.mark.postgres
def test_desktop_indicator_survives_model_thinking_and_ends_with_root(
    tmp_path, monkeypatch, stage2_migrated_postgres_database
):
    async def scenario():
        desktop = _Desktop(partial=False)
        thinking, finish = asyncio.Event(), asyncio.Event()

        async def stream(request):
            if len(model.requests) == 1:
                events = _tool_call(
                    "exec_cell",
                    random_id("call"),
                    {
                        "code": 'return (await computer.windows("Fixture")).content',
                        "yield_time_ms": 30000,
                    },
                )
            else:
                thinking.set()
                await finish.wait()
                events = _text("done")
            for event in events:
                yield event

        model = CallbackScriptedKernelModel(stream)
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        core, session = await _open_test_session(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            model=model,
            computer_host=desktop,
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
        )
        try:
            running = asyncio.create_task(
                session.run_turn(
                    PromptContent.text("List windows"), requested_permission_mode=BYPASS
                )
            )
            await asyncio.wait_for(thinking.wait(), 30)
            assert any(method == "windows" for _, _, method, _ in desktop.calls)
            assert not desktop.idle
            finish.set()
            await running
            assert desktop.idle == [session.session_id]
            await session.run_turn(
                PromptContent.text("Thanks"), requested_permission_mode=BYPASS
            )
            assert desktop.idle == [session.session_id]
        finally:
            finish.set()
            await core.shutdown()

    asyncio.run(scenario())


@pytest.mark.postgres
def test_paste_settles_once_per_input_independently_of_clipboard_restoration(
    tmp_path, monkeypatch, stage2_migrated_postgres_database
):
    # Distinct inputs exercise both the resolved value and ToolError.result in one Cell.
    cases = [
        ("sent", None, "changedExternally", None),
        ("sent", True, "changedExternally", None),
        ("sent", None, "unknown", None),
        ("sent", None, "restored", None),
        ("none", None, "changedExternally", "interference"),
        ("partial", None, "changedExternally", "interference"),
        ("sent", None, "unknown", "wrong_focus"),
    ]
    inputs = []

    class Desktop(_Desktop):
        async def request(self, *, method, data, **kwargs):
            if method != "paste":
                return await super().request(method=method, data=data, **kwargs)
            inputs.append(data["text"])
            dispatch, consumed, clipboard, error = cases[int(data["text"])]
            effect = {
                "dispatch": dispatch,
                "via": "clipboard",
                "consumed": consumed,
                "clipboard": clipboard,
                "pointerMoved": False,
                "foregroundChanged": None,
            }
            reply = {"ok": error is None, "held": [], "effect": effect}
            if error:
                reply["error"] = {"code": error, "message": "Input interrupted."}
            return reply

    code = (
        f"const count = {len(cases)};"
        + """
const {target} = await computer.select("Fixture");
const results = [];
for (let i = 0; i < count; ++i) {
  try { results.push({value:await computer.paste(String(i)), threw:false}); }
  catch (e) { results.push({value:e.result, threw:true}); }
}
return JSON.stringify({target,results});
"""
    )

    async def stream(request):
        events = (
            _tool_call(
                "exec_cell", random_id("call"), {"code": code, "yield_time_ms": 0}
            )
            if len(model.requests) == 1
            else _text("done")
        )
        for event in events:
            yield event

    model = CallbackScriptedKernelModel(stream)

    async def scenario():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        core, session = await _open_test_session(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            model=model,
            computer_host=Desktop(partial=False),
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
        )
        try:
            await session.run_turn(
                PromptContent.text("Paste samples"), requested_permission_mode=BYPASS
            )
            (record,) = await _settled_formal_records(session, expected=1)
            assert record["kind"] == "return", record
            observed = json.loads(record["text"])
            assert inputs == list(map(str, range(len(cases))))
            for result, case in zip(observed["results"], cases, strict=True):
                dispatch, consumed, clipboard, error = case
                value = result["value"]
                assert result["threw"] is (error is not None)
                assert value["target"] == observed["target"]
                assert value["meta"]["status"] == ("ERROR" if error else "SUCCESS")
                effect = value["meta"]["effect"]
                assert effect["dispatch"] == dispatch and effect["consumed"] is consumed
                assert effect["clipboard"] == clipboard
                assert (
                    value["content"][0]["type"] == "text"
                    and value["content"][0]["value"]
                )
        finally:
            await core.shutdown()

    asyncio.run(scenario())


@pytest.mark.postgres
@pytest.mark.parametrize(
    "case,expected",
    [
        ("original", {"status": "SUCCESS", "dispatch": "sent"}),
        ("log", {"status": "SUCCESS", "dispatch": "sent"}),
        ("next", {"status": "SUCCESS", "dispatch": "sent"}),
        ("unread_observation", {"status": "ERROR", "dispatch": None}),
        ("text_only", {"status": "ERROR", "dispatch": None}),
        ("async", {"status": "SUCCESS", "dispatch": "sent"}),
        ("partial", {"status": "ERROR", "dispatch": "partial"}),
        ("copied_parts", {"status": "ERROR", "dispatch": None}),
        ("invalid_reselection", {"status": "ERROR", "dispatch": None}),
    ],
)
def test_explicit_screenshot_export_and_next_cell_click_use_the_provider_image(
    tmp_path,
    monkeypatch,
    stage2_migrated_postgres_database,
    case,
    expected,
):
    desktop = _Desktop(case == "partial")
    with Image.open(BytesIO(desktop.png)) as source:
        rgba = bytes(source.convert("RGBA").getpixel((1, 2)))
    expected_pixel = base64.b64encode(rgba).decode("ascii")
    # A copy retains identical bytes but loses the original object provenance.
    capture = (
        f"const expectedPixel = {json.dumps(expected_pixel)};\n"
        f"const copyParts = {json.dumps(case == 'copied_parts')};\n"
        f"const mode = {json.dumps(case)};\n"
        """
try {
  const shot = await computer.select("Fixture", {screenshot:true});
  const pixels = await computer.pixels(shot.meta.observationId, {x:1,y:2,width:1,height:1});
  if (pixels.content[0].value.rgbaBase64 !== expectedPixel) throw Error("different pixels");
  await tools.write_file({target:{kind:"PATH", path:"shot.png"},
                          image_target:shot.content.find(p => p.type === "image").value});
  if (mode === "log") { console.log(shot.content); return true; }
  if (mode === "unread_observation") console.log({...shot.content.find(p => p.type === "image")});
  if (mode === "next" || mode === "unread_observation") console.log("x".repeat(50000));
  return copyParts ? shot.content.map(part => ({...part})) : shot.content;
} catch(e) { return JSON.stringify({clickResult:{captureError:e.message}}); }
"""
    )
    click = """
let response;
try {
  response = await computer.click([1,2]);
} catch(e) {
  if (!e.result || e.message !== e.result.content[0].value)
    return JSON.stringify({clickResult:{unexpected:e.message}});
  response = e.result;
}
return JSON.stringify({clickResult:{
  status:response.meta.status, dispatch:response.meta.effect?.dispatch ?? null
}});
"""
    if case == "invalid_reselection":
        click = (
            """
try {
  await computer.select("Other", {invalidOption:true});
  return JSON.stringify({clickResult:{acceptedInvalidOption:true}});
} catch(e) {
  if (e.code !== "INVALID_ARGUMENTS") return JSON.stringify({clickResult:{unexpected:e.code}});
}
"""
            + click
        )

    async def scenario():
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
        finished = asyncio.Event()
        delivered = []
        responses = []
        visible = []
        if case == "text_only":
            from tests.support.model_config import test_model_runtime
            from functools import partial
            from tests.support import round3

            monkeypatch.setattr(round3, "test_model_runtime", partial(test_model_runtime, input_modalities=("text",)))
            freeze = ComputerRuntime.freeze_input

            def observe_input(owner, *args):
                snapshot = freeze(owner, *args)
                visible.append(snapshot.visible)
                return snapshot

            monkeypatch.setattr(ComputerRuntime, "freeze_input", observe_input)

        async def stream(request):
            parts = [
                part
                for message in request.compiled_input.messages
                for part in message.content
            ]
            images = [part for part in parts if isinstance(part, LLMImagePart)]
            for part in parts:
                if isinstance(part, LLMTextPart):
                    for line in part.text.splitlines():
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict) and "clickResult" in data:
                            responses.append(data["clickResult"])
            if responses:
                finished.set()
                events = _text("settled")
            elif case == "log" and len(model.requests) == 2:
                # Confirm the actual image even after the page is installed.
                assert len(images) == 1
                events = _tool_call("query_cells", random_id("call"), {})
            elif (images or case == "text_only" and len(model.requests) == 2) and not delivered:
                delivered.append((images, request.wire_input_plan))
                events = _tool_call("exec_cell", random_id("call"), {"code": click})
            elif len(model.requests) == 1:
                args = {"code": capture}
                if case == "async":
                    args["yield_time_ms"] = 0
                events = _tool_call("exec_cell", random_id("call"), args)
            elif case == "next" and not delivered:
                (decision,) = request.compiled_input.tool_result_decisions
                target = thaw_json(decision.native_projection)["next"]
                assert target is not None
                events = _tool_call("read_file", random_id("call"), {"target": target})
            else:
                events = _text("submitted")
            for event in events:
                yield event

        model = CallbackScriptedKernelModel(stream)
        core, session = await _open_test_session(
            tmp_path=tmp_path,
            model=model,
            monkeypatch=monkeypatch,
            computer_host=desktop,
            postgres_dsn=stage2_migrated_postgres_database.runtime_dsn,
        )
        try:
            await session.run_turn(
                PromptContent.text("Observe and click the window"),
                requested_permission_mode=BYPASS,
            )
            await asyncio.wait_for(finished.wait(), 20)
            assert desktop.human_turns == [session.session_id]
            assert responses == [expected], responses
            ((images, plan),) = delivered
            if case == "text_only":
                assert not images
                assert visible[-1].tree and not visible[-1].image
                assert not any(call[2] == "click" for call in desktop.calls)
                return
            if case == "next":
                assert len(model.requests) >= 4
            (image,) = images
            wire = thaw_json(plan.materialization.context_bearing_projection)
            (url,) = wire_images(wire, plan.wire_api)
            media, encoded = url.split(",", 1)
            assert media == f"data:{image.media_type};base64"
            assert (
                base64.b64decode(encoded, validate=True)
                == image.immutable_bytes
                == desktop.png
                == (tmp_path / "shot.png").read_bytes()
            )
            (observe,) = (call for call in desktop.calls if call[2] == "observe")
            if case in ("copied_parts", "invalid_reselection", "unread_observation"):
                assert not any(call[2] == "click" for call in desktop.calls)
                return
            (clicked,) = (call for call in desktop.calls if call[2] == "click")
            assert observe[0] == clicked[0] == session.session_id
            assert observe[1] != clicked[1]
            assert (
                clicked[3]["instance"] == desktop.instance
                and clicked[3]["window"] == desktop.window
            )
            assert clicked[3]["at"] == {
                "pixel": [1, 2],
                "observationId": observe[3]["observationId"],
            }
        finally:
            await core.shutdown()

    asyncio.run(scenario())
