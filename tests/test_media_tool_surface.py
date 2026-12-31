from __future__ import annotations
from pulsara_agent.primitives.permission import PermissionMode

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from pulsara_agent.capability.builtin_catalog import builtin_tool_catalog_entry
from pulsara_agent.conversation_kernel.image_validation import HostPromptImageValidator
from pulsara_agent.conversation_kernel.live import LiveAgentEventBus
from pulsara_agent.conversation_kernel.tool_contracts import (
    KernelToolAuthorizationKind,
)
from pulsara_agent.conversation_kernel.tool_policy import (
    DefaultToolDispatchAuthorizationPolicy,
)
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.identity import derive_id
from pulsara_agent.model_input.contracts import ModelInputScopeKind
from pulsara_agent.ports.tool_execution import ToolInvocationOwnerKind
from pulsara_agent.media import execution
from pulsara_agent.media.source import MediaError, MediaSource, probe_media
from pulsara_agent.tools.builtins.media import (
    MEDIA_TOOL_NAMES,
    validate_media_arguments,
)
from tests.support.model_config import scheduled_task_service
from tests.support.round3 import (
    direct_tool_invocation_context,
    prepare_test_direct_tool_surface,
)
from tests.test_media_frames import video
from tests.test_media_source import wav

SESSION = derive_id("session", "test", "media-surface")
TURN = derive_id("turn", "test", "media-surface")
ENTRY = derive_id("entry", "test", "media-surface")
ATTEMPT = derive_id("attempt", "test", "media-surface")


def port_at(path, validator=None, **owners):
    return DirectKernelToolPort(
        workspace_root=path,
        host_owner_id=derive_id("host", "test", "media-surface"),
        session_id=SESSION,
        live_bus=LiveAgentEventBus(),
        scheduled_tasks=scheduled_task_service(),
        authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        image_validator=validator,
        **owners,
    )


async def invoke(port, name, arguments, *, image=False):
    borrow, context = direct_tool_invocation_context(
        port,
        session_id=SESSION,
        tool_name=name,
        tool_call_id="external-provider-call",
        attempt_id=ATTEMPT,
        turn_id=TURN,
        assistant_entry_id=ENTRY,
    )
    try:
        if image:
            context = replace(context, input_modalities=("text", "image"))
        return await port.invoke(
            tool_name=name,
            arguments=arguments,
            tool_call_id=context.tool_call_id,
            attempt_id=ATTEMPT,
            turn_id=TURN,
            assistant_entry_id=ENTRY,
            invocation_context=context,
        )
    finally:
        borrow.close()


def test_closed_media_fields_and_root_only_catalog():
    for name, fields in (
        ("read_video_frames", {"target", "from", "to", "action", "crop"}),
        ("read_transcript", {"target", "from", "to"}),
        ("annotate_media", {"target", "from", "to", "text"}),
    ):
        entry = builtin_tool_catalog_entry(name)
        assert set(entry.descriptor.input_schema["properties"]) == fields
        assert entry.availability_requirement.allowed_invocation_owners == (
            ToolInvocationOwnerKind.HOST_MAIN_RUN,
        )
    for value in [True, "1", float("nan"), float("inf"), -1]:
        with pytest.raises(ValueError):
            validate_media_arguments(
                "read_transcript",
                {"target": {"kind": "PATH", "path": "x"}, "from": value},
            )
    with pytest.raises(ValueError):
        validate_media_arguments(
            "annotate_media",
            {"target": {"kind": "PATH", "path": "x"}, "from": 0, "to": 1, "text": "  "},
        )
    detail = {"target": {"kind": "PATH", "path": "x"}, "action": "detail"}
    for bounds in ({}, {"from": 0}, {"to": 1}, {"from": 12.32, "to": 14.320001}):
        with pytest.raises(MediaError) as error:
            validate_media_arguments("read_video_frames", dict(detail, **bounds))
        assert error.value.code == "INVALID_RANGE"
    validate_media_arguments(
        "read_video_frames", dict(detail, **{"from": 12.32, "to": 14.32})
    )
    for name in ("read_video_frames", "read_transcript"):
        for value in [None, {}]:
            with pytest.raises(ValueError):
                validate_media_arguments(
                    name,
                    {"target": {"kind": "PATH", "path": "x"}, "continuation": value},
                )


def test_media_hidden_subagent_code_mode_and_forged_entry_denied(tmp_path):
    async def run():
        port = port_at(tmp_path)
        root = prepare_test_direct_tool_surface(
            port, conversation_scope_kind=ModelInputScopeKind.ROOT
        )
        sub = prepare_test_direct_tool_surface(
            port, conversation_scope_kind=ModelInputScopeKind.SUBAGENT
        )
        assert MEDIA_TOOL_NAMES <= {s.name for s in root.model_surface.tool_specs}
        assert not MEDIA_TOOL_NAMES & {s.name for s in sub.model_surface.tool_specs}
        code_names = {
            s.name
            for s in port.freeze_code_mode_tool_directory(
                root, effective_permission_mode=PermissionMode.BYPASS_PERMISSIONS
            ).tool_specs
        }
        assert {"view_image", "read_video_frames", "read_transcript"} <= code_names
        assert "annotate_media" not in code_names
        borrow = port.borrow_tool_surface(sub)
        try:
            for name in MEDIA_TOOL_NAMES:
                auth = await port.authorize(
                    tool_name=name,
                    arguments={},
                    tool_call_id="forged",
                    turn_id=TURN,
                    assistant_entry_id=ENTRY,
                    permission_snapshot=SimpleNamespace(),
                    surface_borrow=borrow,
                    memory_context=SimpleNamespace(),
                )
                assert auth.kind is KernelToolAuthorizationKind.PERMISSION_DENIED
        finally:
            borrow.close()
            await port.aclose()

    asyncio.run(run())


def test_real_frames_and_annotation_use_production_dispatch(tmp_path, monkeypatch):
    opened = []
    original = execution._open_media_source

    def open_media(tool, arguments, **kwargs):
        opened.append(arguments["target"]["path"])
        return original(tool, arguments, **kwargs)

    monkeypatch.setattr(execution, "_open_media_source", open_media)
    path = video(
        tmp_path / "states.mkv", ["red"] * 4 + ["blue"] * 4 + ["red"] * 12, rate=10
    )

    async def run():
        validator = HostPromptImageValidator()
        port = port_at(tmp_path, validator)
        try:
            for bounds in ({}, {"from": 0}, {"to": 1}, {"from": 0, "to": 5}):
                rejected = await invoke(
                    port,
                    "read_video_frames",
                    {
                        "target": {
                            "kind": "PATH",
                            "path": str(tmp_path / "unopened.mkv"),
                        },
                        "action": "detail",
                        **bounds,
                    },
                    image=True,
                )
                assert rejected.state == "APPLICATION_ERROR"
                assert not rejected.pending_images and not opened
                for action in ("overview", "motion"):
                    validate_media_arguments(
                        "read_video_frames",
                        {"target": {"kind": "PATH", "path": str(path)}, "action": action, **bounds},
                    )
            frames = await invoke(
                port,
                "read_video_frames",
                {
                    "target": {"kind": "PATH", "path": str(path)},
                    "action": "detail",
                    "from": 0,
                    "to": 1,
                },
                image=True,
            )
            assert frames.state == "SUCCESS", frames.content
            assert opened == [str(path)]
            assert [part.type for part in frames.content.content] == [
                "text",
                "object",
                "image",
                "object",
                "image",
                "object",
                "image",
            ]
            index = [
                part.value for part in frames.content.content if part.type == "object"
            ]
            assert [item["t"] for item in index] == [0, 0.5, 0.9]
            images = [
                part.value["image_ref"]
                for part in frames.content.content
                if part.type == "image"
            ]
            assert images[0] == images[2] and images[0] != images[1]
            annotation = await invoke(
                port,
                "annotate_media",
                {
                    "target": {"kind": "PATH", "path": str(path)},
                    "from": 0,
                    "to": 0.1,
                    "text": "Changed scene",
                },
            )
            assert annotation.state == "SUCCESS"
            assert annotation.result_facts == {
                "canonical_path": str(path.resolve()),
                "file_mtime_ns": str(path.stat().st_mtime_ns),
            }
            public = annotation.public_value()
            assert public["target"] == {"kind": "PATH", "path": path.name}
            assert public["meta"] == {"status": "SUCCESS"}
            assert [part["type"] for part in public["content"]] == ["text"]
            assert not annotation.pending_images
        finally:
            await port.aclose()
            await validator.aclose()

    asyncio.run(run())


def test_audio_annotation_and_no_video_modality_boundary(tmp_path):
    path = tmp_path / "sound.wav"
    wav(path)
    with MediaSource.open(path) as source:
        info = probe_media(source)
    assert info.video_stream_index is None and info.audio_stream_index is not None

    async def run():
        port = port_at(tmp_path)
        try:
            result = await invoke(
                port,
                "annotate_media",
                {
                    "target": {"kind": "PATH", "path": str(path)},
                    "from": 0,
                    "to": 0.05,
                    "text": "Audio note",
                },
            )
            assert result.state == "SUCCESS", result.content
            result = await invoke(
                port,
                "read_video_frames",
                {"target": {"kind": "PATH", "path": str(path)}},
                image=True,
            )
            assert result.state == "APPLICATION_ERROR"
            assert not result.pending_images
            assert result.content.public_fields["target"] == {"kind": "PATH", "path": path.name}
            assert [part.type for part in result.content.content] == ["text"]
        finally:
            await port.aclose()

    asyncio.run(run())


def test_forged_root_indirect_provenance_is_denied_before_source_read(tmp_path, monkeypatch):
    from pulsara_agent.conversation_kernel.tool_invocations import (
        ToolInvocationSource,
        ToolInvocationSourceKind,
        current_tool_invocation,
    )
    from pulsara_agent.primitives.context import freeze_json

    async def run():
        port = port_at(tmp_path)
        borrow, context = direct_tool_invocation_context(
            port,
            session_id=SESSION,
            tool_name="annotate_media",
            tool_call_id="forged-provider-id",
            attempt_id=ATTEMPT,
            turn_id=TURN,
            assistant_entry_id=ENTRY,
        )
        source = ToolInvocationSource(
            derive_id("call", "test", "indirect"),
            ToolInvocationSourceKind.CODE_MODE_CALL,
            TURN,
            source_exec_attempt_id=ATTEMPT,
            call_sequence=1,
            tool_name="annotate_media",
            original_arguments=freeze_json({}),
        )
        token = current_tool_invocation.set(source)
        try:
            auth = await port.authorize(
                tool_name="annotate_media",
                arguments={},
                tool_call_id="forged-provider-id",
                turn_id=TURN,
                assistant_entry_id=ENTRY,
                permission_snapshot=SimpleNamespace(),
                surface_borrow=borrow,
                memory_context=SimpleNamespace(),
            )
            assert auth.kind is KernelToolAuthorizationKind.PERMISSION_DENIED
            prepared = port.prepare_resolved_invocation(
                tool_name="annotate_media", arguments={}, surface_borrow=borrow
            )
            assert (
                prepared.authorization.kind
                is KernelToolAuthorizationKind.TOOL_UNAVAILABLE
            )
            async def forbidden(*args, **kwargs):
                pytest.fail("Indirect annotation reached media execution")

            monkeypatch.setattr(execution, "execute_media", forbidden)
            with pytest.raises(RuntimeError):
                await port.invoke(
                    tool_name="annotate_media",
                    arguments={
                        "target": {"kind": "PATH", "path": "missing"},
                        "from": 0,
                        "to": 1,
                        "text": "x",
                    },
                    tool_call_id="forged-provider-id",
                    attempt_id=ATTEMPT,
                    turn_id=TURN,
                    assistant_entry_id=ENTRY,
                    invocation_context=replace(context, invocation_source=source),
                )
        finally:
            current_tool_invocation.reset(token)
            borrow.close()
            await port.aclose()

    asyncio.run(run())


def test_text_only_video_still_completes_physical_read(tmp_path):
    path = video(tmp_path / "physical.mkv", ["red", "blue", "red"], rate=3)

    async def run():
        validator = HostPromptImageValidator()
        port = port_at(tmp_path, validator)
        borrow, context = direct_tool_invocation_context(
            port,
            session_id=SESSION,
            tool_name="read_video_frames",
            tool_call_id="physical-read",
            attempt_id=ATTEMPT,
            turn_id=TURN,
            assistant_entry_id=ENTRY,
        )
        try:
            result = await port.invoke(
                tool_name="read_video_frames",
                arguments={
                    "target": {"kind": "PATH", "path": path.name},
                    "action": "detail",
                    "from": 0,
                    "to": 1,
                },
                tool_call_id="physical-read",
                attempt_id=ATTEMPT,
                turn_id=TURN,
                assistant_entry_id=ENTRY,
                invocation_context=replace(context, input_modalities=("text",)),
            )
            assert result.state == "SUCCESS"
            assert (
                len([part for part in result.content.content if part.type == "image"])
                == 3
            )
            assert result.pending_images
        finally:
            borrow.close()
            await port.aclose()
            await validator.aclose()

    asyncio.run(run())


def test_media_settings_freeze_once_off_main_loop_only_for_transcript(tmp_path, monkeypatch):
    import threading
    from time import monotonic
    from pulsara_agent.media.runtime import MediaAsrRuntime

    path = video(tmp_path / "silent-video.mkv", ["red"] * 10)
    failures = []
    original = execution.TranscriptService.read

    async def observe(self, *args, **kwargs):
        page = await original(self, *args, **kwargs)
        failures.extend(error["error"] for error in page.errors)
        return page

    monkeypatch.setattr(execution.TranscriptService, "read", observe)
    main_thread = threading.get_ident()
    reads = []

    def read_settings():
        assert threading.get_ident() != main_thread
        reads.append(True)
        return SimpleNamespace(asr=None, credential_scrub_set=lambda: ())

    async def run():
        runtime = MediaAsrRuntime()
        validator = HostPromptImageValidator()
        port = port_at(
            tmp_path,
            validator,
            read_media_settings=read_settings,
            media_asr_runtime=runtime,
        )
        try:
            annotation = await invoke(
                port,
                "annotate_media",
                {
                    "target": {"kind": "PATH", "path": str(path)},
                    "from": 0,
                    "to": 0.05,
                    "text": "note",
                },
            )
            assert annotation.state == "SUCCESS"
            frames = await invoke(
                port,
                "read_video_frames",
                {
                    "target": {"kind": "PATH", "path": str(path)},
                    "action": "detail",
                    "from": 0,
                    "to": 0.05,
                },
                image=True,
            )
            assert frames.state == "SUCCESS", frames.content
            assert reads == []
            text = await invoke(
                port, "read_transcript", {"target": {"kind": "PATH", "path": str(path)}}
            )
            assert text.state == "APPLICATION_ERROR"
            assert failures == ["NO_AUDIO_TRACK"]
            assert not any(part.type == "object" for part in text.content.content)
            assert reads == []
            wav(tmp_path / "sound.wav")
            from tests.test_media_transcript import Cache

            port._media_cache = Cache()
            missing = await invoke(
                port,
                "read_transcript",
                {"target": {"kind": "PATH", "path": "sound.wav"}},
            )
            assert missing.state == "APPLICATION_ERROR"
            assert failures == ["NO_AUDIO_TRACK", "ASR_NOT_CONFIGURED"]
            assert not any(part.type == "object" for part in missing.content.content)
            assert reads == [True]
        finally:
            await port.aclose()
            await validator.aclose()
            await runtime.aclose(deadline_monotonic=monotonic() + 5)

    asyncio.run(run())
