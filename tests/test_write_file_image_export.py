"""Saved images use the same asset reader and file write authority on both surfaces."""

import asyncio
from io import BytesIO
from threading import Event
from time import monotonic
from unittest.mock import MagicMock

import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from pulsara_agent.capability.builtin_catalog import execution_catalog_entry
from pulsara_agent.conversation_kernel.live import LiveAgentEventBus
from pulsara_agent.conversation_kernel.prompt_content import PROMPT_IMAGE_BLOB_CODEC
from pulsara_agent.conversation_kernel.prompt_storage import (
    PostgresCanonicalImageReferenceReadPort,
)
from pulsara_agent.conversation_kernel.tool_contracts import (
    KernelToolAuthorizationKind,
    KernelToolInvocationContext,
    PreparedResolvedToolInvocation,
)
from pulsara_agent.conversation_kernel.tool_policy import (
    DefaultToolDispatchAuthorizationPolicy,
)
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.identity import random_id
from pulsara_agent.message import ToolResultState
from pulsara_agent.model_input.contracts import ModelInputScopeKind
from pulsara_agent.ports.tool_execution import ToolCall, thaw_tool_json_object
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.primitives.run_permission import (
    RunPermissionAdmissionSource,
    build_run_permission_snapshot,
)
from pulsara_agent.tools.builtins import filesystem
from pulsara_agent.tools.builtins.filesystem import WriteFileTool
from tests.support.images import bound_test_image
from tests.support.round3 import prepare_test_direct_tool_surface


def _asset(fmt="PNG"):
    """Stub only database I/O. The real reader verifies bytes, MIME, dimensions and ID."""
    buf = BytesIO()
    Image.new("RGB", (5, 3), (8, 123, 241)).save(buf, format=fmt)
    image = bound_test_image(Image.MIME[fmt], buf.getvalue(), 5, 3)
    row = dict(
        workspace_id=None,
        media_type=image.media_type,
        codec=PROMPT_IMAGE_BLOB_CODEC,
        logical_size=len(image.immutable_bytes),
        logical_digest=image.content_digest,
        width=image.width,
        height=image.height,
        body=image.immutable_bytes,
    )
    provider = MagicMock()
    connection = provider.connection.return_value.__enter__.return_value
    connection.execute.return_value.fetchone.return_value = row
    return image, PostgresCanonicalImageReferenceReadPort(provider), connection


def _arguments(image, path="shot.png"):
    return {
        "target": {"kind": "PATH", "path": str(path)},
        "image_target": {"kind": "IMAGE_REF", "image_ref": image.image_ref},
    }


def _write(root, reader, arguments, cancelled=lambda: False):
    call = ToolCall(
        random_id("call"), "write_file", arguments, cancel_requested=cancelled
    )
    return WriteFileTool(root, image_reader=reader).execute(
        call, deadline_monotonic=monotonic() + 10
    )


@pytest.mark.parametrize(
    "fmt,suffix",
    [
        ("PNG", ".png"),
        ("JPEG", ".jpg"),
        ("JPEG", ".JPEG"),
        ("WEBP", ".webp"),
    ],
)
def test_export_keeps_encoded_image_and_only_reports_the_created_file(
    tmp_path, fmt, suffix
):
    image, reader, _ = _asset(fmt)
    path = "output/image" + suffix
    args = _arguments(image, path)
    outcome = _write(tmp_path, reader, args)
    assert outcome.status is ToolResultState.SUCCESS
    assert outcome.business_value.public_fields == {
        "target": args["target"],
        "meta": {"bytes_written": len(image.immutable_bytes)},
    }
    assert all(part.type == "text" for part in outcome.business_value.content)
    assert (tmp_path / path).read_bytes() == image.immutable_bytes
    assert (tmp_path / path).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "screen.png",
        [1, 2],
        {"kind": "PATH", "path": "screen.png"},
        {
            "type": "image",
            "value": {"kind": "IMAGE_REF", "image_ref": random_id("image")},
        },
        {"kind": "IMAGE_REF", "image_ref": random_id("observation")},
        {"kind": "IMAGE_REF", "image_ref": random_id("image"), "crop": [0, 0, 1, 1]},
        {"kind": "IMAGE_REF", "image_ref": "image:invalid"},
        {"kind": "IMAGE_REF", "bytes": "AA=="},
    ],
)
def test_image_export_rejects_non_references_before_reading(tmp_path, invalid):
    image, reader, connection = _asset()
    connection.execute.side_effect = AssertionError("Never read an invalid reference")
    args = {**_arguments(image), "image_target": invalid}
    entry = execution_catalog_entry("write_file", code_mode=True)
    assert not Draft202012Validator(
        thaw_tool_json_object(entry.descriptor.input_schema)
    ).is_valid(args)
    assert _write(tmp_path, reader, args).status is ToolResultState.ERROR
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "failure", ["missing", "corrupt", "dimensions", "suffix", "timeout"]
)
def test_invalid_asset_or_suffix_never_creates_a_destination(tmp_path, failure):
    image, reader, connection = _asset()
    query = connection.execute.return_value.fetchone
    if failure == "missing":
        query.return_value = None
    elif failure == "corrupt":
        query.return_value["body"] = b"broken"
    elif failure == "dimensions":
        query.return_value["height"] += 1
    elif failure == "timeout":
        query.side_effect = TimeoutError
    path = "new/frame.jpg" if failure == "suffix" else "new/frame.png"
    args = _arguments(image, path)
    outcome = _write(tmp_path, reader, args)
    assert outcome.status is ToolResultState.ERROR
    assert outcome.business_value.public_fields == {"target": args["target"]}
    assert not list(tmp_path.iterdir())


def test_image_authority_does_not_grant_write_access_or_overwrite(tmp_path):
    image, reader, connection = _asset()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    connection.execute.side_effect = AssertionError(
        "Write scope must be checked before reading"
    )
    with pytest.raises(ValueError):
        _write(workspace, reader, _arguments(image, tmp_path / "outside.png"))
    connection.execute.side_effect = None
    assert not (tmp_path / "outside.png").exists()
    existing = workspace / "shot.png"
    existing.write_bytes(b"original")
    outcome = _write(workspace, reader, _arguments(image))
    assert outcome.status is ToolResultState.ERROR
    assert existing.read_bytes() == b"original"


@pytest.mark.parametrize(
    "phase", ["read", "loading", "staged", "linked", "lost_reply", "write_failure"]
)
def test_image_publication_respects_cancellation_at_the_link_boundary(
    tmp_path, monkeypatch, phase
):
    image, reader, connection = _asset()
    stopped = Event()
    link, fsync = filesystem.os.link, filesystem.os.fsync

    def stage(fd):
        if phase == "write_failure":
            raise OSError("disk full")
        fsync(fd)
        if phase == "staged":
            stopped.set()

    def publish(*args, **kwargs):
        link(*args, **kwargs)
        if phase == "lost_reply":
            raise OSError("lost reply")
        stopped.set()

    if phase == "read":
        stopped.set()
        connection.execute.side_effect = AssertionError(
            "Cancelled before the asset read"
        )
    elif phase == "loading":
        query = connection.execute.return_value.fetchone

        def fetch():
            stopped.set()
            return query.return_value

        query.side_effect = fetch
    monkeypatch.setattr(filesystem.os, "fsync", stage)
    monkeypatch.setattr(filesystem.os, "link", publish)
    outcome = _write(tmp_path, reader, _arguments(image), stopped.is_set)
    path = tmp_path / "shot.png"
    if phase in {"linked", "lost_reply"}:
        assert path.read_bytes() == image.immutable_bytes
        if phase == "lost_reply":
            assert outcome.status is ToolResultState.ERROR
        else:
            assert outcome.status is ToolResultState.SUCCESS
    else:
        assert not path.exists()
        assert outcome.status is (
            ToolResultState.ERROR
            if phase == "write_failure"
            else ToolResultState.INTERRUPTED
        )
    if outcome.status is not ToolResultState.SUCCESS:
        assert outcome.business_value.public_fields == {
            "target": _arguments(image)["target"]
        }
    assert not list(tmp_path.glob(".pulsara-*.tmp"))


@pytest.mark.parametrize(
    "scope", [ModelInputScopeKind.ROOT, ModelInputScopeKind.SUBAGENT]
)
@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.parametrize("outside", [False, True])
def test_native_image_export_obeys_file_approval_before_reading_the_asset(
    tmp_path, scope, mode, outside
):
    async def run():
        image, reader, connection = _asset()
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        destination = (tmp_path if outside else workspace) / "image.png"
        port = DirectKernelToolPort(
            workspace_root=workspace,
            host_owner_id=random_id("host"),
            session_id=random_id("session"),
            scheduled_tasks=object(),
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
            image_reference_read_port=reader,
        )
        args = _arguments(image, destination)
        surface = prepare_test_direct_tool_surface(
            port, effective_permission_mode=mode, conversation_scope_kind=scope
        )
        native = port.borrow_tool_surface(surface)
        permission = build_run_permission_snapshot(
            snapshot_id=random_id("permission"),
            requested_mode=mode,
            effective_mode=mode,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )
        request = dict(
            tool_name="write_file",
            arguments=args,
            tool_call_id=random_id("call"),
            turn_id=random_id("turn"),
            assistant_entry_id=random_id("entry"),
        )
        try:
            connection.execute.side_effect = AssertionError(
                "Unapproved writes cannot read the asset"
            )
            prepared = port.prepare_resolved_invocation(
                tool_name="write_file", arguments=args, surface_borrow=native
            )
            assert isinstance(prepared, PreparedResolvedToolInvocation)
            auth = await port.authorize(
                **request,
                surface_borrow=native,
                permission_snapshot=permission,
                memory_context=None,
            )
            assert not destination.exists()
            if mode is PermissionMode.READ_ONLY:
                assert auth.kind is KernelToolAuthorizationKind.PERMISSION_DENIED
                return
            needs_approval = mode is PermissionMode.ASK_PERMISSIONS or (
                mode is PermissionMode.ACCEPT_EDITS and outside
            )
            assert auth.kind is (
                KernelToolAuthorizationKind.REQUIRE_CONFIRMATION
                if needs_approval
                else KernelToolAuthorizationKind.ALLOW
            )
            context = KernelToolInvocationContext(
                session_id=port._session_id,
                workspace_id=random_id("workspace"),
                turn_id=request["turn_id"],
                assistant_entry_id=request["assistant_entry_id"],
                tool_call_id=request["tool_call_id"],
                attempt_id=random_id("attempt"),
                result_entry_id=random_id("entry"),
                conversation_scope_kind=scope.value,
                host_owner_epoch=surface.access.owner_epoch,
                authorization_reference=auth.reference,
                effective_permission_mode=mode,
                permission_snapshot_fingerprint=permission.snapshot_fingerprint,
                attempt_permission_snapshot_fingerprint=permission.snapshot_fingerprint,
                surface_borrow=native,
                permission_confirmation_granted=needs_approval,
            )
            connection.execute.side_effect = None
            result = await port.invoke(
                **request, attempt_id=context.attempt_id, invocation_context=context
            )
            assert result.state == "SUCCESS"
            assert result.content.public_fields == {
                "target": {
                    "kind": "PATH",
                    "path": str(destination) if outside else destination.name,
                },
                "meta": {"bytes_written": len(image.immutable_bytes)},
            }
            assert destination.read_bytes() == image.immutable_bytes
        finally:
            native.close()
            await port.aclose()

    asyncio.run(run())
