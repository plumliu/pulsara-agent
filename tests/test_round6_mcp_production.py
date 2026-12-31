from __future__ import annotations
from tests.support.mcp import finish_connection_attempts
from tests.support.model_config import scheduled_task_service
from pulsara_agent.identity import derive_id

from pulsara_agent.identity import random_id

from tests.support.model_config import frozen_test_prompt
import asyncio
import ast
from dataclasses import fields
from datetime import datetime, timezone
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
from typing import get_type_hints
from unittest.mock import patch
from uuid import uuid4

import mcp_types as types
import pytest

from pulsara_agent.conversation_kernel.contracts import HostWriterGuard

from pulsara_agent.capability.builtin_catalog import builtin_tool_catalog_entry
from pulsara_agent.cli import build_parser, _mcp_command
from pulsara_agent.conversation_kernel.interaction import (
    KernelInteractionCoordinator,
    ToolInteractionDecisionNotAccepted,
)
from pulsara_agent.conversation_kernel.interaction_arbiter import (
    InteractionAdmissionHooks,
)
from pulsara_agent.conversation_kernel.io import KernelSessionIO
from pulsara_agent.conversation_kernel.live import LiveAgentEventBus
from pulsara_agent.conversation_kernel.live_control import SessionLiveControlOwner
from pulsara_agent.conversation_kernel.memory.contracts import (
    FrozenModelCallMemoryContext,
)
from pulsara_agent.conversation_kernel.mcp import results as mcp_results
from pulsara_agent.conversation_kernel.mcp.input_required import (
    McpInputRequiredFailure,
    McpInputRequiredRoundOwner,
    McpInputRequiredUnsupported,
)
from pulsara_agent.conversation_kernel.mcp.naming import mangle_mcp_tool_names
from pulsara_agent.conversation_kernel.mcp.sdk_facade import (
    BoundedMcpSdkClient,
    MCPError,
    _has_legacy_discovery_fallback_evidence,
    _normalize_legacy_discovery_http_error,
)
from pulsara_agent.conversation_kernel.mcp.contracts import (
    McpAdvertisedCapabilities,
    McpProtocolConformanceError,
    McpTransportOperationError,
)
from pulsara_agent.process_credential_boundary import ProcessCredentialBoundary
from pulsara_agent.conversation_kernel.mcp.sdk_facade import _BoundedTransport
from pulsara_agent.conversation_kernel.mcp.supervisor import (
    McpHostSupervisor as _McpHostSupervisor,
    McpPhysicalConcurrencyKind,
    McpServerState,
    McpSnapshotStale,
    _resource_uri_matches_template,
)
from pulsara_agent.conversation_kernel.tool_surface import McpEffectKind
from pulsara_agent.conversation_kernel.mcp.wire import (
    DEFAULT_MCP_WIRE_BOUNDS,
    McpWireBoundExceeded,
    McpWireBounds,
    bounded_json_loads,
    validate_schema,
)
from pulsara_agent.storage.migrations.manifest import CONVERSATION_KERNEL_RELATIONS
from pulsara_agent.conversation_kernel.vocabulary import (
    APPEND_GUARDS,
    COMMITTED_EVENT_DESCRIPTORS,
    LIVE_EVENT_TYPES,
    SUBJECT_SLOTS,
)
from pulsara_agent.conversation_kernel.repository import (
    AcceptedInteractionDecision,
    ConversationKernelRepository,
    build_prepared_tool_remote_identity_publication,
)
from pulsara_agent.conversation_kernel.runner import (
    ConversationKernelRunner,
)
from pulsara_agent.conversation_kernel.tool_contracts import (
    KernelToolAuthorizationKind,
    KernelToolInvocationContext,
)
from pulsara_agent.conversation_kernel.tool_policy import (
    DefaultToolDispatchAuthorizationPolicy,
)
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.hooks.contracts import (
    ContextOutcome,
    ContinuationOutcome,
    FrozenHookDefinitionView,
    GateOutcome,
    HookEventType,
    PermissionOutcome,
)
from pulsara_agent.llm.adapters.openai.function_tools import (
    lower_openai_function_parameters,
)
from pulsara_agent.llm.input import MessageRole, join_text_content
from pulsara_agent.mcp_config import (
    LocalConfiguredMcpRuntimeSource,
    McpConfiguredEffect,
    McpLocalConfigSourceKind,
    load_mcp_server_configs,
)
from pulsara_agent.model_input.contracts import FrozenToolSpec, ModelInputScopeKind
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.primitives.run_permission import (
    RunPermissionAdmissionSource,
    build_run_permission_snapshot,
)
from pulsara_agent.primitives.context import context_fingerprint, thaw_json
from pulsara_agent.ports.live_agent_event import (
    TextDeltaPayload,
    TextEndPayload,
    TextStartPayload,
    ToolCallDeltaPayload,
    ToolCallEndPayload,
    ToolCallStartPayload,
    live_digest,
)
from tests.support.postgres import guarded_postgres_test_connection, verified_postgres_provider
from tests.support.model_config import (
    acquire_bound_test_writer,
    test_model_resolution_snapshot,
)
from tests.support.round3 import (
    CallbackScriptedKernelModel,
    ScriptedKernelModel,
    StaticContextSourceCollector,
    prepare_test_direct_tool_surface,
)


_TEST_API_KEY_BOUNDARY = ProcessCredentialBoundary()


def McpHostSupervisor(*args, **kwargs):
    kwargs["credential_boundary"] = _TEST_API_KEY_BOUNDARY
    return _McpHostSupervisor(*args, **kwargs)


FIXTURE = Path(__file__).parent / "fixtures" / "round6_mcp_server.py"
LEGACY_FIXTURE = Path(__file__).parent / "fixtures" / "round6_legacy_mcp_server.py"


def _enabled_memory_context() -> FrozenModelCallMemoryContext:
    return FrozenModelCallMemoryContext()


HTTP_FIXTURE = Path(__file__).parent / "fixtures" / "round6_mcp_http_server.py"


class _LegacyOnlyHttpServer(ThreadingHTTPServer):
    observed_methods: list[str]


class _LegacyOnlyHttpHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler contract
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length))
        method = request.get("method")
        assert isinstance(method, str)
        server = self.server
        assert isinstance(server, _LegacyOnlyHttpServer)
        server.observed_methods.append(method)
        request_id = request.get("id")
        if method == "server/discover":
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32000,
                        "message": (
                            "Bad Request: Unsupported protocol version: 2026-07-28 "
                            "(supported versions: 2025-11-25, 2025-06-18, "
                            "2025-03-26, 2024-11-05, 2024-10-07)"
                        ),
                    },
                },
            )
            return
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        assert isinstance(request_id, str | int) and not isinstance(request_id, bool)
        if method == "initialize":
            result: dict[str, object] = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "legacy-only-http-fixture",
                    "version": "1.0.0",
                },
                "instructions": "Legacy-only HTTP fixture.",
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "legacy_http_echo",
                        "description": "Return one input string.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text"],
                            "additionalProperties": False,
                        },
                    }
                ]
            }
        else:
            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": "Method not found"},
                },
            )
            return
        self._send_json(
            200,
            {"jsonrpc": "2.0", "id": request_id, "result": result},
        )


class _RecordingHookDispatcher:
    def __init__(self) -> None:
        self.view = FrozenHookDefinitionView(())
        self.calls: list[tuple[dict[str, object], object]] = []

    def capture_view(self) -> FrozenHookDefinitionView:
        return self.view

    async def dispatch(self, envelope, *, matcher_subject, **_kwargs):
        self.calls.append((envelope.public_input.to_wire(), matcher_subject))
        event = envelope.public_input.event_type
        if event in {
            HookEventType.SESSION_START_EVENT,
            HookEventType.USER_PROMPT_SUBMIT_EVENT,
            HookEventType.PRE_TOOL_USE_EVENT,
            HookEventType.PRE_COMPACT_EVENT,
            HookEventType.POST_COMPACT_EVENT,
        }:
            return GateOutcome()
        if event is HookEventType.PERMISSION_REQUEST_EVENT:
            return PermissionOutcome()
        if event in {
            HookEventType.POST_TOOL_USE_EVENT,
            HookEventType.SUBAGENT_START_EVENT,
        }:
            return ContextOutcome()
        return ContinuationOutcome()


def _seal_mcp_test_port(port: DirectKernelToolPort) -> None:
    """Complete the Builtin owner without replacing the real MCP owner."""

    if port._interaction is None:  # noqa: SLF001

        class _EmptyInteractionPort:
            async def cancel_tool_confirmations(self, **_kwargs) -> None:
                return None

        port.bind_interaction_port(_EmptyInteractionPort())  # type: ignore[arg-type]
    if port._subagent is None:  # noqa: SLF001
        port.bind_subagent_port(  # type: ignore[arg-type]
            type("_EmptySubagentPort", (), {"tool_names": ()})()
        )
    if port._memory is None:  # noqa: SLF001
        port.bind_memory_port(  # type: ignore[arg-type]
            type("_EmptyMemoryPort", (), {"tool_names": ()})()
        )
    if port._capability_reload is None:  # noqa: SLF001
        port.bind_capability_reload_port(object())  # type: ignore[arg-type]
    from tests.support.round3 import bind_offline_computer, _UnavailableTestDecisionPort
    port.bind_decision_port(_UnavailableTestDecisionPort())
    bind_offline_computer(port)
    port.seal_builtin_composition()


async def _meta_arguments(port, borrow, provider_name, arguments):
    from types import SimpleNamespace
    from pulsara_agent.conversation_kernel.tool_contracts import ProcessLocalEffectSettlementDisposition
    semantic = next(item for item in port._mcp_current.root_tool_specs
        if item.provider_tool_name == provider_name or item.remote_tool_name == provider_name)
    result = await port._query_capabilities_result(tool_name="query_capabilities",
        arguments={"target": {"kind":"MCP_TOOL", "server_id":semantic.server_id,
            "remote_tool_name":semantic.remote_tool_name}, "kind":"MCP"},
        invocation_context=SimpleNamespace(surface_borrow=borrow, result_entry_id=random_id("entry")))
    assert result.state == "SUCCESS", result.public_value()
    await port.settle_process_local_effect(result.process_local_settlement,
        ProcessLocalEffectSettlementDisposition.COMMITTED)
    return {"target": result.public_value()["content"][0]["value"]["invocation"]["target"], "arguments": arguments}


def _meta_scripted_model(remote_name, arguments, final_text):
    step = 0
    async def stream(request):
        nonlocal step
        step += 1
        if step == 1:
            events = _generic_tool_stream(block_id="query-mcp", tool_name="query_capabilities",
                arguments={"kind":"MCP", "target":{"kind":"MCP_TOOL", "server_id":"fixture", "remote_tool_name":remote_name}})
        elif step == 2:
            body = join_text_content(next(message for message in reversed(request.compiled_input.messages)
                if message.role is MessageRole.TOOL_RESULT).content)
            token = re.search(r"mcpref:[a-z2-7]{26}", body)
            assert token is not None, body
            events = _generic_tool_stream(block_id="call-mcp", tool_name="call_mcp_tool",
                arguments={"target":{"kind":"MCP_TOOL_REF", "tool_ref":token.group()}, "arguments":arguments})
        else:
            events = _text_stream(final_text if step == 3 else "after reconnect")
        for event in events:
            yield event
    return CallbackScriptedKernelModel(stream)


def _mcp_tool_stream(tool_name: str) -> list[object]:
    arguments = '{"text":"postgres"}'
    return [
        ToolCallStartPayload("call:mcp", "call:mcp", tool_name),
        ToolCallDeltaPayload("call:mcp", "call:mcp", arguments),
        ToolCallEndPayload(
            block_identity="call:mcp",
            tool_call_id="call:mcp",
            tool_name=tool_name,
            arguments_json=arguments,
            utf8_bytes=len(arguments.encode("utf-8")),
            digest=live_digest(arguments),
        ),
    ]


def _mcp_empty_tool_stream(tool_name: str) -> list[object]:
    arguments = "{}"
    return [
        ToolCallStartPayload("call:mcp-long", "call:mcp-long", tool_name),
        ToolCallDeltaPayload("call:mcp-long", "call:mcp-long", arguments),
        ToolCallEndPayload(
            block_identity="call:mcp-long",
            tool_call_id="call:mcp-long",
            tool_name=tool_name,
            arguments_json=arguments,
            utf8_bytes=len(arguments.encode("utf-8")),
            digest=live_digest(arguments),
        ),
    ]


def _generic_tool_stream(
    *, block_id: str, tool_name: str, arguments: dict[str, object]
) -> list[object]:
    encoded = json.dumps(arguments, separators=(",", ":"), sort_keys=True)
    return [
        ToolCallStartPayload(block_id, block_id, tool_name),
        ToolCallDeltaPayload(block_id, block_id, encoded),
        ToolCallEndPayload(
            block_identity=block_id,
            tool_call_id=block_id,
            tool_name=tool_name,
            arguments_json=encoded,
            utf8_bytes=len(encoded.encode("utf-8")),
            digest=live_digest(encoded),
        ),
    ]


def _text_stream(text: str) -> list[object]:
    return [
        TextStartPayload("text:round6"),
        TextDeltaPayload("text:round6", text),
        TextEndPayload(
            "text:round6",
            text,
            len(text.encode("utf-8")),
            live_digest(text),
        ),
    ]


def _config(
    tmp_path: Path,
    *,
    endpoint: str | None = None,
    scope_policy: str = "ROOT_AND_SUBAGENTS",
    enabled: bool = True,
    default_tool_timeout_ms: int | None = None,
    default_effect: str = "AUTO",
    tool_effect_overrides: dict[str, str] | None = None,
    catalog_refresh_interval_ms: int | str = "DISABLED",
    invalid_tool_policy: str = "FAIL_SERVER",
):
    config = tmp_path / "mcp.yaml"
    if endpoint is None:
        transport = {
            "type": "stdio",
            "command": sys.executable,
            "args": [str(FIXTURE)],
        }
    else:
        transport = {
            "type": "streamable_http",
            "endpoint": endpoint,
            "allow_http_localhost": True,
            "stateless_http_asserted": True,
        }
    timeout_line = (
        f"    default_tool_timeout_ms: {default_tool_timeout_ms}\n"
        if default_tool_timeout_ms is not None
        else ""
    )
    effect_lines = (
        f"    effect_policy:\n      default_effect: {default_effect}\n"
        if default_effect != "AUTO"
        else ""
    )
    if tool_effect_overrides:
        effect_lines = (f"    effect_policy:\n      default_effect: {default_effect}\n"
                        f"      tool_effect_overrides: {json.dumps(tool_effect_overrides)}\n")
    exposure_lines = (
        f"    exposure_policy:\n      invalid_tool_policy: {invalid_tool_policy}\n"
    )
    config.write_text(
        "servers:\n"
        "  fixture:\n"
        f"    enabled: {'true' if enabled else 'false'}\n"
        f"    scope_policy: {scope_policy}\n"
        "    supports_parallel_tool_calls: true\n"
        f"    catalog_refresh_interval_ms: {catalog_refresh_interval_ms}\n"
        f"{timeout_line}"
        f"{effect_lines}"
        f"{exposure_lines}"
        f"    transport: {json.dumps(transport)}\n",
        encoding="utf-8",
    )
    return load_mcp_server_configs(user_config_path=config)[0]


@pytest.mark.parametrize(
    ("message", "expected"),
    (
        ("Bad Request: No valid session ID provided", True),
        (
            "Bad Request: Unsupported protocol version: 2026-07-28 "
            "(supported versions: 2025-11-25, 2025-06-18, 2025-03-26, "
            "2024-11-05, 2024-10-07)",
            True,
        ),
        (
            "Bad Request: Unsupported protocol version: 2026-07-28 "
            "(supported versions: 2026-07-28, 2025-11-25)",
            False,
        ),
        (
            "Bad Request: Unsupported protocol version: 2026-07-28 "
            "(supported versions: 2025-99-99, 2024-10-07)",
            False,
        ),
        (
            "Bad Request: Unsupported protocol version: 2026-07-28 "
            "(supported versions: 20251125, 2024-10-07)",
            False,
        ),
        (
            "Bad Request: Unsupported protocol version: 2026-07-28 "
            "(supported versions: 2024-10-07)",
            False,
        ),
        ("Bad Request: arbitrary peer failure", False),
    ),
)
def test_round6_legacy_discovery_fallback_requires_exact_protocol_evidence(
    message: str,
    expected: bool,
) -> None:
    assert _has_legacy_discovery_fallback_evidence(message) is expected


def test_round6_legacy_discovery_http_error_normalization_is_closed() -> None:
    message = (
        "Bad Request: Unsupported protocol version: 2026-07-28 "
        "(supported versions: 2025-11-25, 2025-06-18)"
    )
    raw = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32000, "message": message},
    }
    normalized = _normalize_legacy_discovery_http_error(
        raw,
        request={"jsonrpc": "2.0", "id": 7, "method": "server/discover"},
        response_status=400,
        has_session_id=False,
    )
    assert normalized == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": types.METHOD_NOT_FOUND, "message": message},
    }
    assert raw["id"] is None
    assert (
        _normalize_legacy_discovery_http_error(
            raw,
            request={"jsonrpc": "2.0", "id": 7, "method": "server/discover"},
            response_status=401,
            has_session_id=False,
        )
        is raw
    )
    assert (
        _normalize_legacy_discovery_http_error(
            raw,
            request={"jsonrpc": "2.0", "id": 7, "method": "server/discover"},
            response_status=400,
            has_session_id=True,
        )
        is raw
    )


def test_round6_legacy_only_http_prevalidation_falls_back_to_initialize(
    tmp_path: Path,
) -> None:
    server = _LegacyOnlyHttpServer(("127.0.0.1", 0), _LegacyOnlyHttpHandler)
    server.observed_methods = []
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def exercise() -> None:
        endpoint = f"http://127.0.0.1:{server.server_port}/mcp"
        config = _config(tmp_path, endpoint=endpoint)
        client = BoundedMcpSdkClient(
            config,
            workspace_root=tmp_path,
            notification_callback=lambda _method: asyncio.sleep(0),
            credential_boundary=_TEST_API_KEY_BOUNDARY,
        )
        await client.open()
        try:
            assert client.uses_legacy_initialize
            assert client.protocol_version == "2025-11-25"
            tools = await client.session.list_tools()
            assert client.require_closed_result_type(tools) == "complete"
            assert [item.name for item in tools.tools] == ["legacy_http_echo"]
        finally:
            await client.aclose()

    try:
        asyncio.run(exercise())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert server.observed_methods == [
        "server/discover",
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]


def test_round6_json_shape_is_rejected_before_object_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    def forbidden_loads(_data):
        nonlocal called
        called = True
        raise AssertionError("json.loads ran before the structural bound")

    body = b"[" + b",".join(b"[]" for _ in range(80)) + b"]"
    assert bounded_json_loads(
        body, maximum_bytes=len(body), maximum_nodes=81, maximum_depth=8
    ) == [[] for _ in range(80)]
    monkeypatch.setattr(
        "pulsara_agent.conversation_kernel.mcp.wire.json.loads",
        forbidden_loads,
    )
    with pytest.raises(McpWireBoundExceeded):
        bounded_json_loads(
            body,
            maximum_bytes=len(body),
            maximum_nodes=64,
            maximum_depth=8,
        )
    assert not called


@pytest.mark.parametrize(
    ("uri", "template", "matches"),
    (
        ("fixture://round6/users/alice", "fixture://round6/users/{name}", True),
        ("fixture://round6/tree/a/b", "fixture://round6/tree/{path*}", True),
        ("fixture://round6/search?q=mcp", "fixture://round6/search{?q}", True),
        ("fixture://round6/search", "fixture://round6/search{?q}", True),
        ("fixture://round6/search?admin=true", "fixture://round6/search{?q}", False),
        (
            "fixture://round6/search?q=mcp&admin=true",
            "fixture://round6/search{?q}",
            False,
        ),
        ("fixture://round6/item;id=7", "fixture://round6/item{;id}", True),
        (
            "fixture://round6/item;admin=true",
            "fixture://round6/item{;id}",
            False,
        ),
        ("fixture://round6/users/a/b", "fixture://round6/users/{name}", False),
        ("fixture://round6/value", "fixture://round6/{broken", False),
    ),
)
def test_round6_resource_template_instances_have_closed_admission(
    uri: str, template: str, matches: bool
) -> None:
    assert _resource_uri_matches_template(uri, template) is matches


def test_round6_resource_template_matcher_is_linear_and_adjacent_fail_closed() -> None:
    template = "fixture://round6/" + "{+x}" * 128
    started = monotonic()
    assert not _resource_uri_matches_template(
        "fixture://round6/" + "value" * 128,
        template,
    )
    assert monotonic() - started < 0.1


def test_round6_transport_exception_notification_is_typed(tmp_path: Path) -> None:
    async def exercise() -> None:
        seen: list[str] = []

        async def callback(value: str) -> None:
            seen.append(value)

        config = _config(tmp_path)
        client = BoundedMcpSdkClient(
            config,
            workspace_root=Path.cwd(),
            notification_callback=callback,
            credential_boundary=_TEST_API_KEY_BOUNDARY,
        )
        await client._handle_notification(  # noqa: SLF001
            McpProtocolConformanceError("bad carrier")
        )
        await client._handle_notification(RuntimeError("transport"))  # noqa: SLF001
        assert seen == [
            "pulsara/protocol_conformance_failure",
            "pulsara/transport_failure",
        ]

    asyncio.run(exercise())


async def _installed_runtime(tmp_path: Path):
    supervisor = McpHostSupervisor(
        workspace_root=tmp_path,
        configs=(_config(tmp_path),),
    )
    await supervisor.start()
    await finish_connection_attempts(supervisor)
    runtime = supervisor.install_pending_at_safe_point()
    assert runtime is not None
    return supervisor, runtime


def test_round6_discovery_calls_only_negotiated_listing_capabilities(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_ToolsOnlyFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            candidate = runtime.candidates["fixture"]
            assert candidate.discovery_snapshot.tools
            assert candidate.discovery_snapshot.resources == ()
            assert candidate.discovery_snapshot.resource_templates == ()
            assert candidate.discovery_snapshot.prompts == ()
            assert (
                supervisor.catalog_snapshot().servers[0].status is McpServerState.READY
            )
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round9_discovery_retains_canonical_valid_wire_incompatible_mcp_tool(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, invalid_tool_policy="OMIT_INVALID"),),
            client_factory=_MixedSchemaFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            candidate = runtime.candidates["fixture"]
            snapshot = candidate.discovery_snapshot
            assert snapshot.discovered_tool_count == 2
            assert snapshot.invalid_tool_count == 0
            assert tuple(item.remote_tool_name for item in snapshot.tools) == (
                "fake_echo",
                "intersecting_unions",
            )
            compatible = next(
                item
                for item in runtime.root_tool_specs
                if item.remote_tool_name == "fake_echo"
            )
            assert (
                lower_openai_function_parameters(thaw_json(compatible.input_schema))[
                    "type"
                ]
                == "object"
            )
            assert "intersecting_unions" in {
                item.remote_tool_name for item in runtime.root_tool_specs
            }
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())




def test_round6_host_discovery_reservation_covers_client_open(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "two-servers.yaml"
    transport = json.dumps(
        {
            "type": "stdio",
            "command": sys.executable,
            "args": [str(FIXTURE)],
        }
    )
    config_path.write_text(
        "servers:\n"
        "  first:\n"
        "    enabled: true\n"
        "    catalog_refresh_interval_ms: DISABLED\n"
        f"    transport: {transport}\n"
        "  second:\n"
        "    enabled: true\n"
        "    catalog_refresh_interval_ms: DISABLED\n"
        f"    transport: {transport}\n",
        encoding="utf-8",
    )

    async def exercise() -> None:
        _DiscoveryReservationFakeMcpClient.active_open = 0
        _DiscoveryReservationFakeMcpClient.peak_open = 0
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=load_mcp_server_configs(user_config_path=config_path),
            client_factory=_DiscoveryReservationFakeMcpClient,  # type: ignore[arg-type]
        )
        try:
            await supervisor.start()
            await finish_connection_attempts(supervisor)
            assert _DiscoveryReservationFakeMcpClient.peak_open == 1
        finally:
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_long_remote_tool_name_has_bounded_settleable_identity(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_LongNameFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            semantic = next(
                item
                for item in runtime.root_tool_specs
                if item.remote_tool_name == _LongNameFakeMcpSession.remote_name
            )
            executor = runtime.executors[(semantic.server_id, semantic.remote_tool_name)]
            permit = executor.admit(
                session_id='session:5z3uyfooohbmggby3l6ije7mzy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:atzljbrnatyfps6wohqabxsrce',
                tool_call_id="call:long-remote-name",
            )
            permit.mark_attempt_accepted()
            result = await executor.invoke(permit, {})
            assert result.state == "SUCCESS"
            assert executor.lease._slot.client.session.calls == [
                (_LongNameFakeMcpSession.remote_name, {})
            ]
            assert result.remote_identity == derive_id(
                "mcp-tool", "remote-tool", semantic.server_id,
                str(permit.lease.connection_generation), semantic.remote_tool_name,
            )
            assert result.remote_identity_verification == context_fingerprint(
                "pulsara:mcp-remote-tool-identity:v1",
                {"server_id": semantic.server_id,
                 "connection_generation": permit.lease.connection_generation,
                 "remote_tool_name": semantic.remote_tool_name},
            )
            candidate = build_prepared_tool_remote_identity_publication(
                session_id='session:5z3uyfooohbmggby3l6ije7mzy',
                attempt_id='attempt:4oajl4xe4p4jowyz5ras4ckwcy',
                remote_identity=result.remote_identity,
                remote_identity_verification=result.remote_identity_verification,
                occurred_at=datetime.now(timezone.utc),
                actor_id="tool:mcp",
            )
            assert candidate.remote_identity == result.remote_identity
            assert candidate.remote_identity_verification == result.remote_identity_verification
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_advertised_resource_template_instance_is_readable(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_TemplateResourceFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        arguments = {'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://round6/users/alice"}}
        try:
            for bad in (
                {"target": {"kind": "MCP_RESOURCE_TEMPLATE", "server_id": "fixture", "uri_template": "fixture://unobserved/{name}"}, "uri": "fixture://round6/users/alice"},
                {"target": {"kind": "MCP_RESOURCE_TEMPLATE", "server_id": "fixture", "uri_template": "fixture://round6/users/{name}"}, "uri": "fixture://round6"},
                {"target": {"kind": "MCP_RESOURCE_TEMPLATE", "server_id": "fixture", "uri_template": "fixture://round6/users/{name}"}},
                {"server_id": "fixture", "uri": "fixture://round6/users/alice"},
            ):
                with pytest.raises(ValueError):
                    runtime._validate_standard_operation("read_mcp_resource", bad, scope_kind=ModelInputScopeKind.ROOT)
            permit = runtime.admit_standard_operation(
                tool_name="read_mcp_resource",
                arguments=arguments,
                descriptor_fingerprint="sha256:resource-descriptor",
                session_id='session:thb7hvrgs22eocnwhmz2egts4e',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:2g7vymhkzpph2g2co37y7s4oia',
                tool_call_id="call:template-resource",
            )
            assert permit is not None
            result = await runtime.invoke_standard(
                tool_name="read_mcp_resource",
                arguments=arguments,
                permit=permit,
                scope_kind=ModelInputScopeKind.ROOT,
            )
            assert result.state == "SUCCESS"
            assert b"fixture://round6/users/alice" in result.content
            with pytest.raises(ValueError):
                runtime.admit_standard_operation(
                    tool_name="read_mcp_resource",
                    arguments={'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://round6/users/alice/private"}},
                    descriptor_fingerprint="sha256:resource-descriptor",
                    session_id='session:thb7hvrgs22eocnwhmz2egts4e',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:2g7vymhkzpph2g2co37y7s4oia',
                    tool_call_id="call:template-resource-invalid",
                )
            assert runtime.slot_lease_by_server["fixture"]._slot.active_dispatch_count == 0
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


async def _parallel_probe(runtime, *, session_id: str) -> tuple[bytes, bytes]:
    semantic = next(
        item
        for item in runtime.root_tool_specs
        if item.remote_tool_name == "fixture_parallel_probe"
    )
    executor = runtime.executors[(semantic.server_id, semantic.remote_tool_name)]
    permits = tuple(
        executor.admit(
            session_id=session_id,
            scope_kind=ModelInputScopeKind.ROOT,
            turn_id='turn:tdglhtkirqfq7dqv4s7bn3iory',
            tool_call_id=f"call:parallel:{index}",
        )
        for index in range(2)
    )
    for permit in permits:
        permit.mark_attempt_accepted()
    results = await asyncio.gather(*(executor.invoke(permit, {}) for permit in permits))
    return results[0].content, results[1].content


class _FakeMcpSession:
    async def list_tools(self, *, params=None):
        del params
        return types.ListToolsResult(
            resultType="complete",
            tools=[
                types.Tool(
                    name="fake_echo",
                    description="One fake read-only tool.",
                    inputSchema={
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                    annotations=types.ToolAnnotations(
                        readOnlyHint=True,
                        destructiveHint=False,
                        openWorldHint=False,
                    ),
                )
            ],
        )

    async def list_resources(self, *, params=None):
        del params
        return types.ListResourcesResult(resultType="complete", resources=[])

    async def list_resource_templates(self, *, params=None):
        del params
        return types.ListResourceTemplatesResult(
            resultType="complete", resourceTemplates=[]
        )

    async def list_prompts(self, *, params=None):
        del params
        return types.ListPromptsResult(resultType="complete", prompts=[])

    async def call_tool(self, *_args, **_kwargs):
        return types.CallToolResult(
            resultType="complete",
            content=[types.TextContent(type="text", text="fake-result")],
        )


class _FakeMcpClient:
    instances: list["_FakeMcpClient"] = []

    def __init__(
        self,
        config,
        *,
        workspace_root: Path,
        notification_callback,
        credential_boundary: ProcessCredentialBoundary,
    ) -> None:
        del workspace_root
        self._credential_boundary = credential_boundary
        self._transport = None
        self.config = config
        self.notification_callback = notification_callback
        self.session = _FakeMcpSession()
        self.protocol_version = "2025-11-25"
        self.server_instructions = "fake instructions"
        self.advertised_capabilities = McpAdvertisedCapabilities(
            tools=True,
            resources=True,
            prompts=True,
        )
        self.supports_bounded_stateless_parallelism = False
        self.closed = False
        type(self).instances.append(self)

    def complete_tool_catalog(self, tools) -> None:
        self.completed_tools = tuple(tools)

    async def open(self) -> None:
        return None

    diagnostic_message = BoundedMcpSdkClient.diagnostic_message

    def require_closed_result_type(self, result=None) -> str:
        return str(getattr(result, "result_type", "complete"))

    async def aclose(self) -> None:
        self.closed = True


class _ToolsOnlyFakeMcpSession(_FakeMcpSession):
    async def list_resources(self, *, params=None):
        del params
        raise AssertionError("resources listing is not advertised")

    async def list_resource_templates(self, *, params=None):
        del params
        raise AssertionError("resource templates are not advertised")

    async def list_prompts(self, *, params=None):
        del params
        raise AssertionError("prompts listing is not advertised")


class _ToolsOnlyFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _ToolsOnlyFakeMcpSession()
        self.advertised_capabilities = McpAdvertisedCapabilities(
            tools=True,
            resources=False,
            prompts=False,
        )


class _MixedSchemaFakeMcpSession(_FakeMcpSession):
    def __init__(self) -> None:
        self.call_count = 0

    async def list_tools(self, *, params=None):
        result = await super().list_tools(params=params)
        return types.ListToolsResult(
            resultType="complete",
            tools=[
                *result.tools,
                types.Tool(
                    name="intersecting_unions",
                    description="A valid JSON Schema outside the wire subset.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "value": {
                                "oneOf": [{"type": "string"}],
                                "anyOf": [{"minLength": 1}],
                            }
                        },
                    },
                    annotations=types.ToolAnnotations(readOnlyHint=True),
                ),
            ],
        )

    async def call_tool(self, *args, **kwargs):
        self.call_count += 1
        return await super().call_tool(*args, **kwargs)


class _MixedSchemaFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _MixedSchemaFakeMcpSession()


class _LongNameFakeMcpSession(_FakeMcpSession):
    remote_name = "remote_" + "x" * 5_000

    def __init__(self):
        self.calls = []

    async def call_tool(self, name, **kwargs):
        self.calls.append((name, kwargs["arguments"]))
        return await super().call_tool(name, **kwargs)

    async def list_tools(self, *, params=None):
        del params
        return types.ListToolsResult(
            resultType="complete",
            tools=[
                types.Tool(
                    name=self.remote_name,
                    description="A long-name read-only tool.",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                    annotations=types.ToolAnnotations(readOnlyHint=True),
                )
            ],
        )


class _LongNameFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _LongNameFakeMcpSession()


class _DiscoveryReservationFakeMcpClient(_FakeMcpClient):
    active_open = 0
    peak_open = 0

    async def open(self) -> None:
        type(self).active_open += 1
        type(self).peak_open = max(
            type(self).peak_open,
            type(self).active_open,
        )
        try:
            await asyncio.sleep(0.03)
        finally:
            type(self).active_open -= 1


class _UnsupportedInputFakeMcpSession(_FakeMcpSession):
    async def call_tool(self, *_args, **_kwargs):
        return types.InputRequiredResult(
            resultType="input_required",
            inputRequests={
                "human": types.ElicitRequest(
                    method="elicitation/create",
                    params={"message": "private", "requestedSchema": {}},
                )
            },
            requestState="opaque-private-state",
        )


class _UnsupportedInputFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _UnsupportedInputFakeMcpSession()


class _TemplateResourceFakeMcpSession(_FakeMcpSession):
    async def list_resources(self, *, params=None):
        del params
        return types.ListResourcesResult(resultType="complete", resources=[])

    async def list_resource_templates(self, *, params=None):
        del params
        return types.ListResourceTemplatesResult(
            resultType="complete",
            resourceTemplates=[
                types.ResourceTemplate(
                    name="user",
                    uriTemplate="fixture://round6/users/{name}",
                )
            ],
        )

    async def read_resource(self, uri, **_kwargs):
        return types.ReadResourceResult(
            resultType="complete",
            contents=[
                types.TextResourceContents(
                    uri=str(uri),
                    mimeType="text/plain",
                    text=f"template:{uri}",
                )
            ],
        )


class _TemplateResourceFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _TemplateResourceFakeMcpSession()


class _TransientFakeMcpClient(_FakeMcpClient):
    failures_remaining = 0

    async def open(self) -> None:
        if type(self).failures_remaining:
            type(self).failures_remaining -= 1
            raise ConnectionError("transient fixture connection failure")


class _DelayedTerminalFailureFakeMcpClient(_FakeMcpClient):
    async def open(self) -> None:
        await asyncio.sleep(0.03)
        raise ValueError("terminal fixture connection failure")


class _DelayedSuccessFakeMcpClient(_FakeMcpClient):
    async def open(self) -> None:
        await asyncio.sleep(0.03)


class _SchemaChangingFakeMcpSession(_FakeMcpSession):
    description = "schema-v1"

    async def list_tools(self, *, params=None):
        result = await super().list_tools(params=params)
        result.tools[0].description = type(self).description
        return result


class _SchemaChangingFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _SchemaChangingFakeMcpSession()


class _ProtocolFailureFakeMcpClient(_FakeMcpClient):
    def require_closed_result_type(self, result=None) -> str:
        if isinstance(result, types.CallToolResult):
            raise McpProtocolConformanceError("MCP_RESULT_TYPE_CONFORMANCE_FAILED")
        return super().require_closed_result_type(result)


class _TransportFailureFakeMcpSession(_FakeMcpSession):
    may_have_reached_server = False

    async def call_tool(self, *_args, **_kwargs):
        raise McpTransportOperationError(
            may_have_reached_server=type(self).may_have_reached_server
        )


class _TransportFailureFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _TransportFailureFakeMcpSession()


class _OutputSchemaMismatchFakeMcpSession(_FakeMcpSession):
    async def list_tools(self, *, params=None):
        del params
        return types.ListToolsResult(
            resultType="complete",
            tools=[
                types.Tool(
                    name="fake_echo",
                    description="One fake structured read-only tool.",
                    inputSchema={
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                    outputSchema={
                        "type": "object",
                        "properties": {"count": {"type": "integer"}},
                        "required": ["count"],
                        "additionalProperties": False,
                    },
                    annotations=types.ToolAnnotations(
                        readOnlyHint=True,
                        destructiveHint=False,
                        openWorldHint=False,
                    ),
                )
            ],
        )

    async def call_tool(self, *_args, **_kwargs):
        return types.CallToolResult(
            resultType="complete",
            content=[types.TextContent(type="text", text="private mismatch")],
            structuredContent={"count": "not-an-integer"},
        )


class _OutputSchemaMismatchFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        import anyio
        from pulsara_agent.conversation_kernel.mcp.sdk_facade import SchemaBoundMcpClientSession

        self._streams = (
            *anyio.create_memory_object_stream(1),
            *anyio.create_memory_object_stream(1),
        )
        self.session = SchemaBoundMcpClientSession(self._streams[1], self._streams[2])
        self.session._negotiated_version = "2026-07-28"
        self.protocol_version = "2026-07-28"
        fixture = _OutputSchemaMismatchFakeMcpSession()

        async def send_request(request, _result_type, **_kwargs):
            if request.method == "tools/list":
                return await fixture.list_tools()
            if request.method == "tools/call":
                return await fixture.call_tool()
            return await getattr(fixture, {
                "resources/list": "list_resources",
                "resources/templates/list": "list_resource_templates",
                "prompts/list": "list_prompts",
            }[request.method])()

        self.session.send_request = send_request

    complete_tool_catalog = BoundedMcpSdkClient.complete_tool_catalog

    async def aclose(self):
        for stream in self._streams:
            await stream.aclose()
        await super().aclose()


class _LargeSurfaceFakeMcpSession(_FakeMcpSession):
    async def list_tools(self, *, params=None):
        del params
        return types.ListToolsResult(
            resultType="complete",
            tools=[
                types.Tool(
                    name=f"tool_{index:02d}",
                    description="Bounded test tool.",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                    annotations=types.ToolAnnotations(readOnlyHint=True),
                )
                for index in range(129)
            ],
        )


class _LargeSurfaceFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _LargeSurfaceFakeMcpSession()


class _SlowStandardReadFakeMcpSession(_FakeMcpSession):
    async def list_resources(self, *, params=None):
        del params
        return types.ListResourcesResult(
            resultType="complete",
            resources=[
                types.Resource(
                    uri="fixture://slow/resource",
                    name="slow-resource",
                    mimeType="text/plain",
                )
            ],
        )

    async def read_resource(self, *_args, **_kwargs):
        await asyncio.sleep(10)
        raise AssertionError("bounded MCP standard read did not time out")


class _SlowStandardReadFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _SlowStandardReadFakeMcpSession()


class _UnsupportedDialectFakeMcpSession(_FakeMcpSession):
    async def list_tools(self, *, params=None):
        result = await super().list_tools(params=params)
        result.tools[0].input_schema["$schema"] = "https://example.invalid/future"
        return result


class _UnsupportedDialectFakeMcpClient(_FakeMcpClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.session = _UnsupportedDialectFakeMcpSession()


def test_round6_stdio_discovery_direct_tool_resource_and_prompt(tmp_path: Path) -> None:
    async def exercise() -> None:
        supervisor, runtime = await _installed_runtime(tmp_path)
        try:
            assert len(runtime.root_tool_specs) == 4
            echo = next(
                item
                for item in runtime.root_tool_specs
                if item.remote_tool_name == "fixture_echo"
            )
            executor = runtime.executors[(echo.server_id, echo.remote_tool_name)]
            permit = executor.admit(
                session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                tool_call_id="tool-call:1",
            )
            permit.mark_attempt_accepted()
            result = await executor.invoke(permit, {"text": "hello"})
            assert result.state == "SUCCESS"
            assert b"fixture:hello" in result.content
            stdio_slot = runtime.slot_lease_by_server["fixture"]._slot  # noqa: SLF001
            assert (
                stdio_slot.concurrency_kind is McpPhysicalConcurrencyKind.SERIAL_SESSION
            )
            serial_results = await _parallel_probe(runtime, session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy')
            assert all(b"parallel:no" in item for item in serial_results)

            resource_permit = runtime.admit_standard_operation(
                tool_name="read_mcp_resource",
                arguments={'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://round6/resource"}},
                descriptor_fingerprint="sha256:resource-descriptor",
                session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                tool_call_id="tool-call:resource",
            )
            assert resource_permit is not None
            resource = await runtime.invoke_standard(
                tool_name="read_mcp_resource",
                arguments={'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://round6/resource"}},
                permit=resource_permit,
                scope_kind=ModelInputScopeKind.ROOT,
            )
            assert b"round6 resource body" in resource.content

            prompt = await supervisor.preview_user_prompt(
                {"kind": "MCP_PROMPT", "server_id": "fixture", "name": "round6_prompt"},
                {"topic": "MCP"},
            )
            assert prompt["state"] == "ready"
            assert "Discuss MCP" in prompt["text"]

        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_stdio_legacy_initialize_normalizes_implicit_complete(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        config_path = tmp_path / "legacy-mcp.yaml"
        transport = json.dumps(
            {
                "type": "stdio",
                "command": sys.executable,
                "args": [str(LEGACY_FIXTURE)],
            }
        )
        config_path.write_text(
            "servers:\n"
            "  legacy:\n"
            "    enabled: true\n"
                "    scope_policy: ROOT_ONLY\n"
            "    catalog_refresh_interval_ms: DISABLED\n"
            f"    transport: {transport}\n",
            encoding="utf-8",
        )
        (config,) = load_mcp_server_configs(user_config_path=config_path)
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(config,),
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            assert (
                runtime.candidates["legacy"].discovery_snapshot.protocol_version
                == "2025-11-25"
            )
            assert runtime.candidates["legacy"].discovery_snapshot.resources == ()
            assert (
                runtime.candidates["legacy"].discovery_snapshot.resource_templates == ()
            )
            assert runtime.candidates["legacy"].discovery_snapshot.prompts == ()
            (echo,) = runtime.root_tool_specs
            assert echo.remote_tool_name == "legacy_echo"
            executor = runtime.executors[(echo.server_id, echo.remote_tool_name)]
            permit = executor.admit(
                session_id='session:tqomikq3fcgadm6sdh7zbbtgda',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:zwrjd2zu27abngapao6cbc5u6u',
                tool_call_id="tool-call:legacy",
            )
            permit.mark_attempt_accepted()
            result = await executor.invoke(permit, {"text": "hello"})
            assert result.state == "SUCCESS"
            assert b"legacy:hello" in result.content
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_runtime_only_reconnect_preserves_semantic_surface_until_safe_point(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        _FakeMcpClient.instances.clear()
        first_config = _config(tmp_path, default_tool_timeout_ms=10_000)
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(first_config,),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        second_config = _config(tmp_path, default_tool_timeout_ms=20_000)
        assert (
            first_config.semantic_config_fingerprint
            == second_config.semantic_config_fingerprint
        )
        assert (
            first_config.runtime_config_fingerprint
            != second_config.runtime_config_fingerprint
        )
        old_executor = next(iter(first.executors.values()))
        try:
            supervisor.reload_configs((second_config,))
            # A runtime-only reconnect is not a provider-visible catalog
            # transition.  The dirty physical slot is still fenced below, while
            # the semantic catalog remains byte-identical until its replacement
            # candidate reaches the safe point.
            reconnecting_catalog = supervisor.catalog_snapshot()
            assert (
                reconnecting_catalog.semantic_fingerprint
                == first.catalog_snapshot.semantic_fingerprint
            )
            assert reconnecting_catalog.servers[0].status is McpServerState.READY
            assert supervisor.install_pending_at_safe_point() is None
            reconnecting_inspection = supervisor.inspect_discovery_catalog()
            assert reconnecting_inspection.tools == ()
            assert (
                reconnecting_inspection.catalog_snapshot.servers[0].exposed_tool_count
                == 0
            )
            assert (
                reconnecting_inspection.configured_servers[0].resolved_config_identity
                == second_config.resolved_config_identity
            )
            assert not reconnecting_inspection.configured_servers[
                0
            ].status_matches_config
            with pytest.raises(McpSnapshotStale):
                old_executor.admit(
                    session_id='session:t27jbgbhxwm2aoobyft5xudi3i',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:eirpehrijaxkayahvj5yxnwhfa',
                    tool_call_id="call:old-runtime",
                )
            deadline = monotonic() + 2
            while monotonic() < deadline:
                task = supervisor._tasks.get("fixture")  # noqa: SLF001
                if task is not None and task.done():
                    task.result()
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("runtime-only MCP reconnect did not finish")
            discovered_replacement = supervisor.inspect_discovery_catalog()
            assert len(discovered_replacement.tools) == 1
            assert (
                discovered_replacement.configured_servers[0].resolved_config_identity
                == second_config.resolved_config_identity
            )
            assert discovered_replacement.configured_servers[0].status_matches_config
            second = supervisor.install_pending_at_safe_point()
            assert second is not None
            try:
                assert (
                    first.catalog_snapshot.semantic_fingerprint
                    == second.catalog_snapshot.semantic_fingerprint
                )
                assert (
                    first.root_tool_specs[0].descriptor_fingerprint
                    == second.root_tool_specs[0].descriptor_fingerprint
                )
                permit = next(iter(second.executors.values())).admit(
                    session_id='session:t27jbgbhxwm2aoobyft5xudi3i',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:6sosfsakqna4xyy6kjnevq32ha',
                    tool_call_id="call:new-runtime",
                )
                permit.release()
            finally:
                second.release()
        finally:
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round9_old_draining_slot_failure_keeps_old_config_provenance(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        first_config = _config(tmp_path, default_tool_timeout_ms=10_000)
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(first_config,),
            client_factory=_DelayedSuccessFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        old_slot = next(iter(first.candidates.values())).slot_lease._slot  # noqa: SLF001
        try:
            second_config = _config(tmp_path, default_tool_timeout_ms=20_000)
            supervisor.reload_configs((second_config,))
            supervisor._report_slot_failure(  # noqa: SLF001
                old_slot,
                "OLD_DRAINING_SLOT_FAILURE",
                False,
            )

            inspection = supervisor.inspect_discovery_catalog()
            assert inspection.catalog_snapshot.servers[0].status is (
                McpServerState.FAILED_TERMINAL
            )
            assert inspection.catalog_snapshot.servers[0].exposed_tool_count == 0
            assert inspection.tools == ()
            assert (
                inspection.configured_servers[0].resolved_config_identity
                == second_config.resolved_config_identity
            )
            assert not inspection.configured_servers[0].status_matches_config
        finally:
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round9_semantic_config_reload_publishes_catalog_only_successor(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        first_config = _config(tmp_path)
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(first_config,),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        successor = None
        try:
            changed_config = _config(tmp_path, default_effect="EXTERNAL_EFFECT")
            assert (
                changed_config.semantic_config_fingerprint
                != first_config.semantic_config_fingerprint
            )
            supervisor.reload_configs((changed_config,))
            owner_catalog = supervisor.catalog_snapshot()
            assert owner_catalog.servers[0].status is McpServerState.CONNECTING

            successor = supervisor.install_pending_at_safe_point()
            assert successor is not None
            assert successor.root_tool_specs == ()
            assert (
                successor.catalog_snapshot.semantic_fingerprint
                == owner_catalog.semantic_fingerprint
            )
        finally:
            if successor is not None:
                successor.release()
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_replacement_attempt_keeps_installed_catalog_status_stable(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        _FakeMcpClient.instances.clear()
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        before = supervisor.catalog_snapshot()
        try:
            supervisor._start_connect("fixture")  # noqa: SLF001
            during = supervisor.catalog_snapshot()
            assert during.semantic_fingerprint == before.semantic_fingerprint
            assert during.servers[0].status is McpServerState.READY
            task = supervisor._tasks["fixture"]  # noqa: SLF001
            await task
            pending = supervisor.catalog_snapshot()
            assert pending.semantic_fingerprint == before.semantic_fingerprint
            assert pending.servers[0].status is McpServerState.READY
        finally:
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round9_mcp_failure_publishes_catalog_only_successor(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_DelayedTerminalFailureFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        assert first.catalog_snapshot.servers[0].status is McpServerState.CONNECTING
        try:
            task = supervisor._tasks["fixture"]  # noqa: SLF001
            await task
            owner_catalog = supervisor.catalog_snapshot()
            assert owner_catalog.servers[0].status is McpServerState.FAILED_TERMINAL
            assert (
                owner_catalog.semantic_fingerprint
                != first.catalog_snapshot.semantic_fingerprint
            )

            successor = supervisor.install_pending_at_safe_point()
            assert successor is not None
            try:
                assert successor.root_tool_specs == first.root_tool_specs == ()
                assert (
                    successor.catalog_snapshot.semantic_fingerprint
                    == owner_catalog.semantic_fingerprint
                )
                assert (
                    successor.catalog_snapshot.servers[0].status
                    is McpServerState.FAILED_TERMINAL
                )
            finally:
                successor.release()
        finally:
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("complete_discovery", [False, True])
def test_mcp_start_returns_before_discovery_and_keeps_cleanup_owned(
    tmp_path: Path, complete_discovery: bool,
) -> None:
    async def exercise() -> None:
        opening = asyncio.Event()
        release_open = asyncio.Event()
        closing = asyncio.Event()
        release_close = asyncio.Event()

        class ControlledClient(_FakeMcpClient):
            async def open(self) -> None:
                opening.set()
                await release_open.wait()

            async def aclose(self) -> None:
                closing.set()
                await release_close.wait()
                await super().aclose()

        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=ControlledClient,
        )
        first = successor = None
        close = None
        try:
            # The timeout detects a test hang; the gate proves startup does not
            # depend on network/discovery completion.
            await asyncio.wait_for(supervisor.start(), 1)
            await asyncio.wait_for(opening.wait(), 1)
            connection = supervisor._tasks["fixture"]  # noqa: SLF001
            assert not connection.done()
            first = supervisor.install_pending_at_safe_point()
            assert first is not None
            assert first.root_tool_specs == ()
            assert first.catalog_snapshot.servers[0].status is McpServerState.CONNECTING

            if complete_discovery:
                release_open.set()
                await asyncio.wait_for(connection, 1)
                inspection = supervisor.inspect_discovery_catalog()
                assert inspection.catalog_snapshot.servers[0].status is McpServerState.READY
                assert inspection.catalog_snapshot.servers[0].discovered_tool_count == 1
                assert first.root_tool_specs == ()
                successor = supervisor.install_pending_at_safe_point()
                assert successor is not None
                assert tuple(spec.remote_tool_name for spec in successor.root_tool_specs) == ("fake_echo",)
                successor.release()
                successor = None

            first.release()
            first = None
            close = asyncio.create_task(supervisor.aclose())
            await asyncio.wait_for(closing.wait(), 1)
            assert not close.done()
            if not complete_discovery:
                assert not connection.done()
            release_close.set()
            await asyncio.wait_for(close, 1)
            assert connection.done()
            assert not supervisor._connection_tasks  # noqa: SLF001
        finally:
            release_open.set()
            release_close.set()
            if successor is not None:
                successor.release()
            if first is not None:
                first.release()
            if close is not None:
                await close
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round9_late_mcp_discovery_is_visible_without_surface_publication(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_DelayedSuccessFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        successor = None
        try:
            assert first.catalog_snapshot.servers[0].status is McpServerState.CONNECTING
            assert first.catalog_snapshot.servers[0].discovered_tool_count == 0

            await supervisor._tasks["fixture"]  # noqa: SLF001
            effective_before = supervisor.catalog_snapshot()
            assert effective_before.servers[0].status is McpServerState.READY
            assert effective_before.servers[0].discovered_tool_count == 0

            inspection = supervisor.inspect_discovery_catalog()
            assert inspection.catalog_snapshot.servers[0].status is McpServerState.READY
            assert inspection.catalog_snapshot.servers[0].discovered_tool_count == 1
            assert inspection.catalog_snapshot.servers[0].exposed_tool_count == 1
            assert tuple(
                item.semantic.remote_tool_name for item in inspection.tools
            ) == ("fake_echo",)
            assert len(inspection.configured_servers) == 1
            assert (
                inspection.configured_servers[0].resolved_config_identity
                == supervisor.configs[0].resolved_config_identity
            )
            assert (
                inspection.configured_servers[0].source_kind
                == McpLocalConfigSourceKind.USER.value
            )
            assert inspection.configured_servers[0].status_matches_config

            # Management inspection must not publish or mutate the provider surface.
            effective_after = supervisor.catalog_snapshot()
            assert (
                effective_after.semantic_fingerprint
                == effective_before.semantic_fingerprint
            )
            assert effective_after.servers[0].discovered_tool_count == 0

            successor = supervisor.install_pending_at_safe_point()
            assert successor is not None
            assert successor.catalog_snapshot.servers[0].discovered_tool_count == 1
        finally:
            if successor is not None:
                successor.release()
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())




def test_reload_capabilities_name_is_one_complete_hard_cut() -> None:
    descriptor = builtin_tool_catalog_entry("reload_capabilities").descriptor

    assert descriptor.name == "reload_capabilities"
    with pytest.raises(KeyError):
        builtin_tool_catalog_entry("reload_plugins")


def test_round6_terminal_failure_retires_only_exact_pending_slot(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        _FakeMcpClient.instances.clear()
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        installed = supervisor._installed["fixture"]  # noqa: SLF001
        try:
            supervisor._start_connect("fixture")  # noqa: SLF001
            await supervisor._tasks["fixture"]  # noqa: SLF001
            failed = supervisor._pending["fixture"]  # noqa: SLF001
            failed_slot = failed.slot_lease._slot  # noqa: SLF001
            assert failed_slot is not installed.slot_lease._slot  # noqa: SLF001
            failed_slot.report_transport_failure(
                "MCP_PROTOCOL_CONFORMANCE_FAILED", retryable=False
            )
            assert supervisor._installed["fixture"] is installed  # noqa: SLF001
            assert "fixture" not in supervisor._pending  # noqa: SLF001
            assert (
                supervisor.catalog_snapshot().servers[0].status is McpServerState.READY
            )
            deadline = monotonic() + 2
            while failed_slot in supervisor._all_slots and monotonic() < deadline:  # noqa: SLF001
                await asyncio.sleep(0.01)
            assert failed_slot not in supervisor._all_slots  # noqa: SLF001
            assert failed_slot.client.closed
            assert supervisor._slots["fixture"] is installed.slot_lease._slot  # noqa: SLF001
        finally:
            first.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_tool_failure_matrix_separates_exact_response_from_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def invoke_with(client_factory, *, call_id: str):
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=client_factory,
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            semantic = next(iter(runtime.root_tool_specs))
            executor = runtime.executors[(semantic.server_id, semantic.remote_tool_name)]
            permit = executor.admit(
                session_id='session:jiztxctq27fn75sefs4ifbfzvq',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:4dkrueyqhkesbx4pjfnb7hxwhe',
                tool_call_id=call_id,
            )
            permit.mark_attempt_accepted()
            session = executor.lease._slot.client.session
            with patch.object(session, "call_tool", wraps=session.call_tool) as call:
                result = await executor.invoke(permit, {"text": "bounded"})
            call.assert_awaited_once()
            assert permit.state.value == "RELEASED"
            return result
        finally:
            runtime.release()
            await supervisor.aclose()

    protocol_failure = asyncio.run(
        invoke_with(_ProtocolFailureFakeMcpClient, call_id="call:protocol")
    )
    assert protocol_failure.state == "SYSTEM_ERROR"
    assert b"MCP_RESULT_TYPE_CONFORMANCE_FAILED" in protocol_failure.content

    output_mismatch = asyncio.run(
        invoke_with(_OutputSchemaMismatchFakeMcpClient, call_id="call:output")
    )
    assert output_mismatch.state == "SYSTEM_ERROR"
    assert b"MCP_OUTPUT_SCHEMA_MISMATCH" in output_mismatch.content
    assert b"private mismatch" not in output_mismatch.content
    assert "$.count" in output_mismatch.content.decode("utf-8")
    assert "not-an-integer" in output_mismatch.content.decode("utf-8")

    monkeypatch.setattr(
        "pulsara_agent.conversation_kernel.mcp.supervisor._render_typed_result",
        lambda _result: (_ for _ in ()).throw(ValueError("private payload")),
    )
    lowering_failure = asyncio.run(invoke_with(_FakeMcpClient, call_id="call:lowering"))
    assert lowering_failure.state == "SYSTEM_ERROR"
    assert b"MCP_RESULT_LOWERING_FAILED" in lowering_failure.content
    assert ValueError.__name__.encode() in lowering_failure.content
    assert b"private payload" in lowering_failure.content

    _TransportFailureFakeMcpSession.may_have_reached_server = False
    unwritten = asyncio.run(
        invoke_with(_TransportFailureFakeMcpClient, call_id="call:unwritten")
    )
    assert unwritten.state == "SYSTEM_ERROR"
    assert b"MCP_TRANSPORT_UNWRITTEN" in unwritten.content

    _TransportFailureFakeMcpSession.may_have_reached_server = True
    unknown = asyncio.run(
        invoke_with(_TransportFailureFakeMcpClient, call_id="call:unknown")
    )
    assert unknown.state == "SYSTEM_ERROR"
    assert b"MCP_TRANSPORT_OUTCOME_UNKNOWN" in unknown.content


@pytest.mark.parametrize("default_effect", ("READ_ONLY", "EXTERNAL_EFFECT"))
@pytest.mark.parametrize("failure", ("sse", "timeout", "cancel", "bug"))
def test_mcp_call_failure_preserves_outcome_and_cancellation(
    tmp_path: Path,
    default_effect: str,
    failure: str,
) -> None:
    async def exercise():
        calls = 0

        class Client(_FakeMcpClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.session.call_tool = self.fail

            async def fail(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                if failure == "sse":
                    raise MCPError(
                        code=types.CONNECTION_CLOSED,
                        message="SSE stream ended and reconnection attempts were exhausted",
                    )
                if failure == "timeout":
                    raise TimeoutError("MCP tool operation deadline expired")
                if failure == "cancel":
                    raise asyncio.CancelledError()
                raise RuntimeError("injected implementation defect")

        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, default_effect=default_effect),),
            client_factory=Client,
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            executor = next(iter(runtime.executors.values()))
            permit = executor.admit(
                session_id='session:wrofat77wvcxtwhfmgxsenmrli',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:63tkghpnryt6t3hsfjuizpzv5e',
                tool_call_id="call:failure-continuation",
            )
            permit.mark_attempt_accepted()
            if failure == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    await executor.invoke(permit, {"text": "observe"})
            else:
                with patch.object(mcp_results, "_mcp_failure_notice", wraps=mcp_results._mcp_failure_notice) as notice:
                    result = await executor.invoke(permit, {"text": "observe"})
                notice.assert_called_once_with(McpEffectKind(default_effect))
                assert result.state == "SYSTEM_ERROR"
                assert result.kind == "TEXT"
                body = result.content.decode("utf-8")
                expected = {
                    "sse": "SSE stream ended",
                    "timeout": "deadline expired",
                    "bug": "injected implementation defect",
                }
                assert expected[failure] in body
            assert calls == 1
            assert permit.state.value == "RELEASED"
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_mcp_sdk_diagnostic_keeps_details_and_scrubs_actual_credentials(
    tmp_path: Path,
) -> None:
    boundary = ProcessCredentialBoundary("private-process-value")
    client = BoundedMcpSdkClient(
        _config(tmp_path),
        workspace_root=tmp_path,
        notification_callback=lambda _method: asyncio.sleep(0),
        credential_boundary=boundary,
    )
    transport = _BoundedTransport(DEFAULT_MCP_WIRE_BOUNDS)
    transport._secret_values = ("private-mcp-value",)
    client._transport = transport
    error = MCPError(
        code=types.CONNECTION_CLOSED,
        message="SSE stream ended: private-process-value private-mcp-value; request /page failed",
    )
    message = client.diagnostic_message(error)
    assert "SSE stream ended" in message
    assert "request /page failed" in message
    assert "private-process-value" not in message
    assert "private-mcp-value" not in message


@pytest.mark.postgres
@pytest.mark.parametrize("dynamic", (False, True))
@pytest.mark.parametrize("default_effect", ("READ_ONLY", "EXTERNAL_EFFECT"))
@pytest.mark.parametrize("stop_during_call", (False, True))
def test_mcp_sse_failure_continues_batch_and_agent_loop(
    stage2_migrated_postgres_database,
    tmp_path: Path,
    dynamic: bool,
    default_effect: str,
    stop_during_call: bool,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    session_id = derive_id("session", "test-fixture", f"session:mcp-continuation:{uuid4().hex}")
    lease = acquire_bound_test_writer(
        repository,
        session_id=session_id,
        workspace_id=random_id("workspace"),
        writer_owner_id=random_id("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )
    (tmp_path / "independent.txt").write_text(
        "independent work continues", encoding="utf-8"
    )

    async def exercise():
        physical_calls = 0
        started, release = asyncio.Event(), asyncio.Event()
        if not stop_during_call:
            release.set()

        class Client(_MixedSchemaFakeMcpClient if dynamic else _FakeMcpClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.session.call_tool = self.fail

            async def fail(self, *_args, **_kwargs):
                nonlocal physical_calls
                physical_calls += 1
                started.set()
                await release.wait()
                raise MCPError(
                    code=types.CONNECTION_CLOSED,
                    message="SSE stream ended and reconnection attempts were exhausted",
                )

        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, default_effect=default_effect),),
            client_factory=Client,
        )
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:6qfxzwje2tb5inaqte4s5fu4yi',
            session_id=session_id,
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)

        async def stream(request):
            if request.model_call_index == 1:
                events = _generic_tool_stream(block_id="call:inspect", tool_name="query_capabilities",
                    arguments={"kind":"MCP", "target":{"kind":"MCP_TOOL", "server_id":"fixture",
                        "remote_tool_name":"intersecting_unions" if dynamic else "fake_echo"}})
            elif request.model_call_index == 2:
                previous = next(item for item in reversed(request.compiled_input.messages) if item.role is MessageRole.TOOL_RESULT)
                token = re.search(r"mcpref:[a-z2-7]{26}", join_text_content(previous.content))
                assert token is not None
                arguments = {"target":{"kind":"MCP_TOOL_REF", "tool_ref":token.group()},
                    "arguments":{"value":"observe"} if dynamic else {"text":"observe"}}
                events = [
                    *_generic_tool_stream(block_id="call:broken-mcp", tool_name="call_mcp_tool", arguments=arguments),
                    *_generic_tool_stream(block_id="call:independent", tool_name="read_file",
                        arguments={"target":{"kind":"PATH", "path":"independent.txt"}}),
                ]
            else:
                events = _text_stream("connection failed; independent work completed")
            for event in events:
                yield event

        model = CallbackScriptedKernelModel(stream)
        runner = ConversationKernelRunner(
            model_resolution_snapshot_provider=test_model_resolution_snapshot,
            repository=repository,
            writer_lease=lease,
            model=model,
            tools=port,
            live_bus=LiveAgentEventBus(),
            context_source_collector=StaticContextSourceCollector(),
        )
        try:
            task = asyncio.create_task(
                runner.run_turn(
                    frozen_test_prompt(
                        "inspect the remote source and read independent.txt"
                    )
                )
            )
            if stop_during_call:
                await asyncio.wait_for(started.wait(), timeout=5)
                task.cancel()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert physical_calls == 1
                assert len(model.requests) == 2
                return
            with patch.object(mcp_results, "_mcp_failure_notice", return_value="fixture remote outcome") as notice:
                result = await task
            notice.assert_called_once_with(McpEffectKind(default_effect))
            assert result.final_text == "connection failed; independent work completed"
            assert result.tool_call_count == 3
            assert physical_calls == 1
            before, after = (
                model.requests[-2].compiled_input,
                model.requests[-1].compiled_input,
            )
            assert after.system_prompt == before.system_prompt
            assert after.tools == before.tools
            assert after.messages[: len(before.messages)] == before.messages
            bodies = [join_text_content(item.content) for item in after.messages if item.role is MessageRole.TOOL_RESULT]
            failed = bodies[-2]
            assert "SSE stream ended" in failed
            assert notice.return_value in failed
            assert "independent work continues" in bodies[-1]
        finally:
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

    asyncio.run(exercise())
    rows = repository.rehydrate_session(
        session_id=session_id, deadline_monotonic=monotonic() + 30
    )
    results = [row for row in rows if row["entry_kind"] == "TOOL_RESULT"]
    assert len(results) == (2 if stop_during_call else 3)


@pytest.mark.parametrize("failure", ("sse", "transport"))
def test_mcp_standard_read_keeps_connection_failure_detail(
    tmp_path: Path, failure: str
) -> None:
    async def exercise():
        calls = 0

        class Client(_SlowStandardReadFakeMcpClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.session.read_resource = self.fail

            async def fail(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                if failure == "transport":
                    raise McpTransportOperationError(may_have_reached_server=True)
                raise MCPError(
                    code=types.CONNECTION_CLOSED,
                    message="SSE stream ended and reconnection attempts were exhausted",
                )

        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=Client,
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        arguments = {'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://slow/resource"}}
        try:
            permit = runtime.admit_standard_operation(
                tool_name="read_mcp_resource",
                arguments=arguments,
                descriptor_fingerprint="resource-descriptor",
                session_id='session:3qzoc6pdmhzviikq6ok7je2yfu',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:w7c7upnqceifyjchads64u7o6i',
                tool_call_id="call:read-failure",
            )
            result = await runtime.invoke_standard(
                tool_name="read_mcp_resource",
                arguments=arguments,
                permit=permit,
                scope_kind=ModelInputScopeKind.ROOT,
            )
            assert result.state == "SYSTEM_ERROR"
            body = result.content.decode("utf-8")
            assert (
                "SSE stream ended"
                if failure == "sse"
                else "MCP_TRANSPORT_OUTCOME_UNKNOWN"
            ) in body
            assert calls == 1
            assert permit.state.value == "RELEASED"
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_unsupported_input_required_preserves_external_effect_unknown(
    tmp_path: Path,
) -> None:
    async def invoke(default_effect: str):
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, default_effect=default_effect),),
            client_factory=_UnsupportedInputFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            executor = next(iter(runtime.executors.values()))
            permit = executor.admit(
                session_id=derive_id("session", "test-fixture", f"session:input-required:{default_effect}"),
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:g4jamomerc5hvzznyaotsfom6q',
                tool_call_id=f"call:{default_effect}",
            )
            permit.mark_attempt_accepted()
            session = executor.lease._slot.client.session
            with patch.object(session, "call_tool", wraps=session.call_tool) as call:
                result = await executor.invoke(permit, {"text": "bounded"})
            call.assert_awaited_once()
            assert permit.state.value == "RELEASED"
            assert b"opaque-private-state" not in result.content
            return result
        finally:
            runtime.release()
            await supervisor.aclose()

    read_only = asyncio.run(invoke("READ_ONLY"))
    assert read_only.state == "SYSTEM_ERROR"
    assert b"MCP_INPUT_REQUIRED_UNSUPPORTED" in read_only.content
    with patch.object(mcp_results, "_mcp_failure_notice", wraps=mcp_results._mcp_failure_notice) as notice:
        external = asyncio.run(invoke("EXTERNAL_EFFECT"))
    notice.assert_called_once_with(McpEffectKind.EXTERNAL_EFFECT)
    assert external.state == "SYSTEM_ERROR"
    assert b"MCP_INPUT_REQUIRED_ELICITATION_UNSUPPORTED" in external.content




def test_round6_standard_remote_read_has_one_bounded_operation_timeout(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, default_tool_timeout_ms=1_000),),
            client_factory=_SlowStandardReadFakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            permit = runtime.admit_standard_operation(
                tool_name="read_mcp_resource",
                arguments={'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://slow/resource"}},
                descriptor_fingerprint="sha256:resource-descriptor",
                session_id='session:cvnmzolif3db3m3a73i6vzqlka',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:2tft5wzj2hh3gasvoo6felsfgi',
                tool_call_id="call:standard-timeout",
            )
            assert permit is not None
            started = monotonic()
            result = await runtime.invoke_standard(
                tool_name="read_mcp_resource",
                arguments={'target': {"kind":'MCP_RESOURCE', "server_id":"fixture", 'uri':"fixture://slow/resource"}},
                permit=permit,
                scope_kind=ModelInputScopeKind.ROOT,
            )
            assert monotonic() - started < 2
            assert result.state == "SYSTEM_ERROR"
            assert b"MCP_STANDARD_READ_TIMEOUT" in result.content
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_unsupported_schema_dialect_never_installs_candidate(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_UnsupportedDialectFakeMcpClient,  # type: ignore[arg-type]
        )
        try:
            await supervisor.start()
            await finish_connection_attempts(supervisor)
            assert supervisor.catalog_snapshot().servers[0].status is McpServerState.FAILED_TERMINAL
            assert supervisor.install_pending_at_safe_point() is not None
            assert supervisor.catalog_snapshot().servers[0].exposed_tool_count == 0
        finally:
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_dirty_fence_blocks_new_dispatch_but_pre_admission_drains(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor, runtime = await _installed_runtime(tmp_path)
        try:
            echo = next(
                item
                for item in runtime.root_tool_specs
                if item.remote_tool_name == "fixture_echo"
            )
            executor = runtime.executors[(echo.server_id, echo.remote_tool_name)]
            admitted = executor.admit(
                session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                tool_call_id="tool-call:before-dirty",
            )
            runtime.slot_lease_by_server["fixture"]._slot.mark_dirty()  # noqa: SLF001
            with pytest.raises(McpSnapshotStale):
                executor.admit(
                    session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                    tool_call_id="tool-call:after-dirty",
                )
            admitted.mark_attempt_accepted()
            known = await executor.invoke(admitted, {"text": "drain"})
            assert b"fixture:drain" in known.content
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_dirty_candidate_cannot_publish_at_safe_point(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        _FakeMcpClient.instances.clear()
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        candidate = supervisor._pending["fixture"]  # noqa: SLF001
        candidate.slot_lease._slot.mark_dirty()  # noqa: SLF001
        try:
            runtime = supervisor.install_pending_at_safe_point()
            assert runtime is not None
            try:
                assert runtime.root_tool_specs == ()
                assert "fixture" in supervisor._pending  # noqa: SLF001
            finally:
                runtime.release()
        finally:
            await supervisor.aclose()

    asyncio.run(exercise())


def test_round6_list_changed_storm_coalesces_and_installs_fresh_lease(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        _FakeMcpClient.instances.clear()
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_FakeMcpClient,  # type: ignore[arg-type]
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        first = supervisor.install_pending_at_safe_point()
        assert first is not None
        old_executor = next(iter(first.executors.values()))
        old_slot = first.slot_lease_by_server["fixture"]._slot  # noqa: SLF001
        try:
            await asyncio.gather(
                *(
                    _FakeMcpClient.instances[0].notification_callback(
                        "notifications/tools/list_changed"
                    )
                    for _ in range(32)
                )
            )
            assert old_slot.dirty_generation == 32
            with pytest.raises(McpSnapshotStale):
                old_executor.admit(
                    session_id='session:dnsc3xcuock3b3fz3myv6t6d7a',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:fgyzcoedrv2bbyjidkij64paci',
                    tool_call_id="call:stale",
                )

            deadline = monotonic() + 3
            while monotonic() < deadline:
                task = supervisor._refresh_tasks.get("fixture")  # noqa: SLF001
                if (
                    task is not None
                    and task.done()
                ):
                    task.result()
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("coalesced MCP reconcile did not complete")
            assert len(_FakeMcpClient.instances) == 1
            assert not _FakeMcpClient.instances[0].closed
            second = supervisor.install_pending_at_safe_point()
            assert second is not None
            try:
                assert second.runtime_generation_id != first.runtime_generation_id
                assert second.slot_lease_by_server["fixture"]._slot is old_slot
                fresh = next(iter(second.executors.values()))
                permit = fresh.admit(
                    session_id='session:dnsc3xcuock3b3fz3myv6t6d7a',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:vbgt43i3qhv5xjmunkbka6obgy',
                    tool_call_id="call:fresh",
                )
                permit.release()
            finally:
                second.release()
        finally:
            first.release()
            await supervisor.aclose()
        assert all(item.closed for item in _FakeMcpClient.instances)

    asyncio.run(exercise())


def test_round6_first_failure_releases_readiness_before_background_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        retry_started, release_retry = asyncio.Event(), asyncio.Event()
        attempts = []
        class Client(_FakeMcpClient):
            async def open(self):
                attempts.append(self)
                if len(attempts) == 1:
                    raise RuntimeError("first connection failed")
                retry_started.set()
                await release_retry.wait()

        async def immediate_retry(owner, server_id, _delay):
            await asyncio.sleep(0)
            owner._start_connect(server_id)

        monkeypatch.setattr(_McpHostSupervisor, "_retry_after", immediate_retry)
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path, configs=(_config(tmp_path),), client_factory=Client,
        )
        runtime = None
        try:
            await supervisor.start()
            first = supervisor._tasks["fixture"]
            await asyncio.wait_for(finish_connection_attempts(supervisor), 1)
            await asyncio.wait_for(retry_started.wait(), 1)
            assert first.result().state is McpServerState.FAILED_RETRYABLE
            assert len(attempts) == 2
            assert supervisor.catalog_snapshot().servers[0].status is McpServerState.CONNECTING
            assert not supervisor._tasks["fixture"].done()
            release_retry.set()
            await supervisor._tasks["fixture"]
            runtime = supervisor.install_pending_at_safe_point()
            assert runtime is not None
            assert supervisor.catalog_snapshot().servers[0].status is McpServerState.READY
        finally:
            release_retry.set()
            if runtime is not None:
                runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())



def test_round6_permission_matrix_is_local_and_scope_surface_is_stable(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, tool_effect_overrides={"fixture_echo": "READ_ONLY"}),),
        )
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:mpb7n43ja4kri63x6vzied3cmm',
            session_id='session:6zhufomqduz6x4wcaleyiq2f3m',
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        surface = prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        borrow = port.borrow_tool_surface(surface)
        echo = next(
            item
            for item in port._mcp_current.root_tool_specs
            if item.provider_tool_name.endswith("fixture_echo")
        )
        effect = next(
            item
            for item in port._mcp_current.root_tool_specs
            if item.provider_tool_name.endswith("fixture_effect")
        )
        try:
            decisions: dict[
                tuple[PermissionMode, str], KernelToolAuthorizationKind
            ] = {}
            for mode in PermissionMode:
                permission = build_run_permission_snapshot(
                    snapshot_id=derive_id("permission", "test-fixture", f"permission:{mode.value}"),
                    requested_mode=mode,
                    effective_mode=mode,
                    admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
                )
                for semantic, arguments in (
                    (echo, {"text": "read"}),
                    (effect, {"value": "effect"}),
                ):
                    call_id = f"call:{mode.value}:{semantic.provider_tool_name}"
                    decision = await port.authorize(
                        tool_name="call_mcp_tool",
                        arguments=await _meta_arguments(port, borrow, semantic.provider_tool_name, arguments),
                        tool_call_id=call_id,
                        turn_id='turn:2xp6wtr7zict6zayr4kdgireum',
                        assistant_entry_id='entry:mjbqlitwrnojm2ywmk6xzrb7du',
                        permission_snapshot=permission,
                        surface_borrow=borrow,
                        memory_context=_enabled_memory_context(),
                    )
                    decisions[(mode, semantic.provider_tool_name)] = decision.kind
            assert all(
                decisions[(mode, echo.provider_tool_name)] is KernelToolAuthorizationKind.ALLOW
                for mode in PermissionMode
            )
            assert (
                decisions[(PermissionMode.READ_ONLY, effect.provider_tool_name)]
                is KernelToolAuthorizationKind.PERMISSION_DENIED
            )
            assert (
                decisions[(PermissionMode.ASK_PERMISSIONS, effect.provider_tool_name)]
                is KernelToolAuthorizationKind.REQUIRE_CONFIRMATION
            )
            assert (
                decisions[(PermissionMode.ACCEPT_EDITS, effect.provider_tool_name)]
                is KernelToolAuthorizationKind.REQUIRE_CONFIRMATION
            )
            assert (
                decisions[(PermissionMode.BYPASS_PERMISSIONS, effect.provider_tool_name)]
                is KernelToolAuthorizationKind.ALLOW
            )
            assert surface.model_surface.surface_fingerprint
        finally:
            borrow.close()
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

        root_only = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, scope_policy="ROOT_ONLY"),),
        )
        await root_only.start()
        await finish_connection_attempts(root_only)
        runtime = root_only.install_pending_at_safe_point()
        assert runtime is not None
        try:
            assert runtime.root_tool_specs
            assert runtime.subagent_tool_specs == ()
            root_inspection = root_only.inspect_discovery_catalog(
                ModelInputScopeKind.ROOT
            )
            child_inspection = root_only.inspect_discovery_catalog(
                ModelInputScopeKind.SUBAGENT
            )
            assert len(root_inspection.configured_servers) == 1
            assert child_inspection.configured_servers == ()
            assert child_inspection.catalog_snapshot.servers == ()
            assert child_inspection.tools == ()
            assert (
                runtime.catalog_for_scope(ModelInputScopeKind.SUBAGENT).servers
                == ()
            )
            child_owner = root_only.freeze_capability_source_snapshot_set(
                conversation_scope_kind=ModelInputScopeKind.SUBAGENT,
            )
            assert child_owner.source_snapshots == ()
            assert child_owner.catalog_snapshot.servers == ()
            arguments = {"target": {"kind": "MCP_RESOURCE", "server_id": "fixture", "uri": "fixture://round6/resource"}}
            runtime._validate_standard_operation("read_mcp_resource", arguments, scope_kind=ModelInputScopeKind.ROOT)
            with pytest.raises(ValueError):
                runtime.admit_standard_operation(
                    tool_name="read_mcp_resource",
                    arguments=arguments,
                    descriptor_fingerprint="sha256:resource-descriptor",
                    session_id='session:g7kqyvbwicnfvtw6ebmeo45jwa',
                    scope_kind=ModelInputScopeKind.SUBAGENT,
                    turn_id='turn:h2g7tkxc3t3s7qaeuv3uyoxu7m',
                    tool_call_id="call:child-resource",
                )
            assert runtime.slot_lease_by_server["fixture"]._slot.active_dispatch_count == 0
        finally:
            runtime.release()
            await root_only.aclose()

    asyncio.run(exercise())


@pytest.mark.postgres
def test_round6_postgres_runner_commits_attempt_before_real_mcp_effect(
    stage2_migrated_postgres_database,
    tmp_path: Path,
) -> None:
    _exercise_postgres_mcp_effect_and_reconnect(
        stage2_migrated_postgres_database, tmp_path, with_images=False
    )


@pytest.mark.postgres
def test_k4_images_preserve_prefix_across_real_mcp_effect_and_reconnect(
    stage2_migrated_postgres_database,
    tmp_path: Path,
) -> None:
    _exercise_postgres_mcp_effect_and_reconnect(
        stage2_migrated_postgres_database, tmp_path, with_images=True
    )


def _exercise_postgres_mcp_effect_and_reconnect(
    stage2_migrated_postgres_database,
    tmp_path: Path,
    *,
    with_images: bool,
) -> None:
    from pulsara_agent.conversation_kernel.prompt_content import freeze_canonical_prompt
    from pulsara_agent.llm.input import FrozenPromptContent, LLMImagePart, LLMTextPart
    from tests.test_kernel_image_input_k2_postgres import _image

    workspace_id = random_id("workspace")
    image = _image()
    first_prompt = (
        freeze_canonical_prompt(
            FrozenPromptContent(
                (
                    LLMTextPart("use the configured MCP tool"),
                    image,
                    LLMTextPart("same image again"),
                    image,
                )
            )
        )
        if with_images
        else frozen_test_prompt("use the configured MCP tool")
    )
    second_prompt = (
        freeze_canonical_prompt(FrozenPromptContent((image, image)))
        if with_images
        else frozen_test_prompt("continue after reconnect")
    )
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    session_id = derive_id("session", "test-fixture", f"session:round6:{uuid4().hex}")
    lease = acquire_bound_test_writer(
        repository,
        session_id=session_id,
        workspace_id=workspace_id,
        writer_owner_id=random_id("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )

    async def exercise() -> tuple[object, object, str, ScriptedKernelModel]:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
        )
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:kbav6xzxarmakf57sa6g65g65u',
            session_id=session_id,
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        dynamic_name = "fixture_echo"
        model = _meta_scripted_model(dynamic_name, {"text":"postgres"}, "mcp complete")
        runner = ConversationKernelRunner(
            model_resolution_snapshot_provider=test_model_resolution_snapshot,
            repository=repository,
            writer_lease=lease,
            model=model,
            tools=port,
            live_bus=LiveAgentEventBus(),
            context_source_collector=StaticContextSourceCollector(),
        )
        try:
            first_result = await runner.run_turn(first_prompt)
            supervisor.reconnect("fixture")
            connection = supervisor._tasks["fixture"]  # noqa: SLF001
            await connection
            second_result = await runner.run_turn(second_prompt)
            return first_result, second_result, dynamic_name, model
        finally:
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

    result, second_result, dynamic_name, model = asyncio.run(exercise())
    assert result.final_text == "mcp complete"
    assert result.tool_call_count == 2
    assert second_result.final_text == "after reconnect"
    before_reconnect = model.requests[2].compiled_input
    after_reconnect = model.requests[3].compiled_input
    assert after_reconnect.system_prompt == before_reconnect.system_prompt
    assert after_reconnect.tools == before_reconnect.tools
    assert (
        after_reconnect.messages[: len(before_reconnect.messages)]
        == before_reconnect.messages
    )
    if with_images:
        # I13: physical reconnect preserves both image occurrences already
        # installed; the new pure-image turn adds two more by suffix only.
        for request, expected_count in zip(model.requests, (2, 2, 2, 4), strict=True):
            images = tuple(
                part
                for message in request.compiled_input.messages
                for part in message.content
                if isinstance(part, LLMImagePart)
            )
            assert images == (image,) * expected_count
    rows = repository.rehydrate_session(
        session_id=session_id,
        deadline_monotonic=monotonic() + 30,
    )
    assert [row["entry_kind"] for row in rows] == [
        "USER_MESSAGE",
        "ASSISTANT_TOOL_REQUEST",
        "TOOL_RESULT",
        "ASSISTANT_TOOL_REQUEST",
        "TOOL_RESULT",
        "ASSISTANT_MESSAGE",
        "USER_MESSAGE",
        "ASSISTANT_MESSAGE",
    ]
    assert dynamic_name in str(rows[1])
    assert "fixture:postgres" in str(rows[4])
    from jsonschema import Draft202012Validator
    from pulsara_agent.capability.source_query import call_mcp_tool_output_schema, query_output_schema
    from pulsara_agent.conversation_kernel.tool_outputs import PostgresToolOutputReadPort
    from pulsara_agent.ports.tool_execution import thaw_tool_json_object

    output_reader = PostgresToolOutputReadPort(provider, session_id=session_id, workspace_id=workspace_id)
    for row, schema in ((rows[2], query_output_schema()), (rows[4], call_mcp_tool_output_schema())):
        complete = output_reader.read_result({"kind": "SESSION_ENTRY", "entry_id": row["id"]})
        Draft202012Validator(schema).validate(thaw_tool_json_object(complete.value))
    events = repository.events_after(
        session_id=session_id,
        after_sequence=0,
        limit=16,
        deadline_monotonic=monotonic() + 30,
    )
    event_types = tuple(row["event_type"] for row in events)
    required_order = (
        "UserMessageAccepted",
        "AssistantToolRequestAccepted",
        "CapabilityDecisionAccepted",
        "ToolAttemptAccepted",
        "ToolResultAccepted",
        "AssistantMessageAccepted",
    )
    assert tuple(sorted(required_order, key=event_types.index)) == required_order
    assert (
        event_types.index("ToolAttemptAccepted")
        < event_types.index("ToolRemoteIdentityPublished")
        < max(index for index,value in enumerate(event_types) if value == "ToolResultAccepted")
    )
    with guarded_postgres_test_connection(stage2_migrated_postgres_database.runtime_dsn) as connection:
        assert connection.execute(
            "SELECT id FROM pulsara_v3.interaction_decisions WHERE session_id = %s AND subject_kind = 'MCP_INPUT'",
            (session_id,),
        ).fetchall() == []
        columns = connection.execute(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'pulsara_v3'"
        ).fetchall()
    assert set(CONVERSATION_KERNEL_RELATIONS) <= {table for table, _ in columns}
    assert "mcp_generation" not in {column for _, column in columns}


@pytest.mark.postgres
def test_round6_long_remote_name_exact_result_reaches_canonical_acceptance(
    stage2_migrated_postgres_database,
    tmp_path: Path,
) -> None:
    provider = verified_postgres_provider(stage2_migrated_postgres_database.runtime_dsn)
    repository = ConversationKernelRepository(provider)
    session_id = derive_id("session", "test-fixture", f"session:round6-long:{uuid4().hex}")
    lease = acquire_bound_test_writer(
        repository,
        session_id=session_id,
        workspace_id=random_id("workspace"),
        writer_owner_id=random_id("host"),
        lease_seconds=30,
        deadline_monotonic=monotonic() + 30,
    )

    async def exercise() -> object:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
            client_factory=_LongNameFakeMcpClient,  # type: ignore[arg-type]
        )
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:t6dujgbaxha6xlrwwmansdt3wi',
            session_id=session_id,
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        dynamic_name = _LongNameFakeMcpSession.remote_name
        runner = ConversationKernelRunner(
            model_resolution_snapshot_provider=test_model_resolution_snapshot,
            repository=repository,
            writer_lease=lease,
            model=_meta_scripted_model(dynamic_name, {}, "long name settled"),
            tools=port,
            live_bus=LiveAgentEventBus(),
            context_source_collector=StaticContextSourceCollector(),
        )
        try:
            return await runner.run_turn(frozen_test_prompt("invoke the long-name MCP tool"))
        finally:
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

    result = asyncio.run(exercise())
    assert result.final_text == "long name settled"
    assert result.tool_call_count == 2
    rows = repository.rehydrate_session(
        session_id=session_id,
        deadline_monotonic=monotonic() + 30,
    )
    assert [row["entry_kind"] for row in rows] == [
        "USER_MESSAGE",
        "ASSISTANT_TOOL_REQUEST",
        "TOOL_RESULT",
        "ASSISTANT_TOOL_REQUEST",
        "TOOL_RESULT",
        "ASSISTANT_MESSAGE",
    ]
    events = repository.events_after(
        session_id=session_id,
        after_sequence=0,
        limit=16,
        deadline_monotonic=monotonic() + 30,
    )
    event_types = tuple(row["event_type"] for row in events)
    assert event_types.index("ToolRemoteIdentityPublished") < max(
        index for index, value in enumerate(event_types) if value == "ToolResultAccepted"
    )


def test_round6_same_schema_reconnect_keeps_semantics_and_old_borrow(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor, first = await _installed_runtime(tmp_path)
        second = None
        try:
            first_surface = tuple(
                (item.provider_tool_name, item.descriptor_fingerprint)
                for item in first.root_tool_specs
            )
            first_echo = next(
                item
                for item in first.root_tool_specs
                if item.remote_tool_name == "fixture_echo"
            )
            first_executor = first.executors[(first_echo.server_id, first_echo.remote_tool_name)]
            admitted_old = first_executor.admit(
                session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                tool_call_id="tool-call:old-admitted",
            )
            admitted_old.mark_attempt_accepted()
            supervisor.reconnect("fixture")
            deadline = monotonic() + 10
            while monotonic() < deadline:
                task = supervisor._tasks.get("fixture")  # noqa: SLF001
                if task is not None and task.done():
                    task.result()
                    second = supervisor.install_pending_at_safe_point()
                    if second is not None:
                        break
                await asyncio.sleep(0.01)
            assert second is not None
            assert (
                tuple(
                    (item.provider_tool_name, item.descriptor_fingerprint)
                    for item in second.root_tool_specs
                )
                == first_surface
            )
            assert first.runtime_generation_id != second.runtime_generation_id
            # The exact pre-fence admission drains on its old client, while a
            # new admission cannot be minted from the retiring generation.
            old_known = await first_executor.invoke(admitted_old, {"text": "old"})
            assert b"fixture:old" in old_known.content
            with pytest.raises(McpSnapshotStale):
                first_executor.admit(
                    session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                    scope_kind=ModelInputScopeKind.ROOT,
                    turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                    tool_call_id="tool-call:old-after-fence",
                )
            second_echo = next(
                item
                for item in second.root_tool_specs
                if item.remote_tool_name == "fixture_echo"
            )
            second_executor = second.executors[(second_echo.server_id, second_echo.remote_tool_name)]
            new_permit = second_executor.admit(
                session_id='session:qcxkhtntcrrxggj2dfjkj7xdjy',
                scope_kind=ModelInputScopeKind.ROOT,
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                tool_call_id="tool-call:new",
            )
            new_permit.mark_attempt_accepted()
            new_known = await second_executor.invoke(new_permit, {"text": "new"})
            assert b"fixture:new" in new_known.content
            assert first_executor.lease.connection_generation < second_executor.lease.connection_generation
            assert old_known.remote_identity != new_known.remote_identity
            assert old_known.remote_identity_verification != new_known.remote_identity_verification
        finally:
            first.release()
            if second is not None:
                second.release()
            await supervisor.aclose()

    asyncio.run(exercise())




def test_round6_config_disable_rebuilds_surface_and_old_borrow_drains(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path, tool_effect_overrides={"fixture_echo": "READ_ONLY"}),),
        )
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:j7jpfcc42ktkhqt7brnajmmyny',
            session_id='session:o46r5a6j53mt6ahctc5hserqky',
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        old_surface = prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        old_dynamic = next(
            item
            for item in port._mcp_current.root_tool_specs
            if item.provider_tool_name.endswith("fixture_echo")
        )
        old_borrow = port.borrow_tool_surface(old_surface)
        meta = await _meta_arguments(port, old_borrow, old_dynamic.provider_tool_name, {"text":"old-batch"})
        disabled = _config(tmp_path, enabled=False)
        try:
            assert await port.reload_mcp_configs(
                (disabled,), deadline_monotonic=monotonic() + 30
            ) == frozenset({"fixture"})
            port.prepare_tool_surface_safe_point()
            new_surface = prepare_test_direct_tool_surface(
                port,
                conversation_scope_kind=ModelInputScopeKind.ROOT,
            )
            assert not any(
                item.name.startswith("mcp__")
                for item in new_surface.model_surface.tool_specs
            )

            # A pinned surface borrow is not a physical dispatch permit.  Once
            # config disable fences the slot, only a permit admitted before the
            # fence may drain; authorization attempted afterward must fail.
            permission = build_run_permission_snapshot(
                snapshot_id='permission:nxtlg4se3fk7jzi47eu4etc4ri',
                requested_mode=PermissionMode.READ_ONLY,
                effective_mode=PermissionMode.READ_ONLY,
                admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
            )
            authorization = await port.authorize(
                tool_name="call_mcp_tool", arguments=meta,
                tool_call_id="call:disable-old",
                turn_id='turn:vb4fdzl3ytcweesb64zuaudpsa',
                assistant_entry_id='entry:hwjwv3oojkolrw7ke26qre2fk4',
                permission_snapshot=permission,
                surface_borrow=old_borrow,
                memory_context=_enabled_memory_context(),
            )
            assert authorization.kind is KernelToolAuthorizationKind.TOOL_UNAVAILABLE
        finally:
            old_borrow.close()
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

    asyncio.run(exercise())


class _InteractionRepository:
    def accept_tool_interaction_decision(self, guard, **kwargs):
        del guard
        return AcceptedInteractionDecision(
            str(kwargs["decision_id"]),
            str(kwargs["command_id"]),
            str(kwargs["decision"]),
            str(kwargs["assistant_entry_id"]),
            str(kwargs["tool_call_id"]),
            kwargs["attempt_id"],
            kwargs["result_entry_id"],
            str(kwargs["permission_snapshot_fingerprint"]),
            kwargs.get("result_id"),
            1 if kwargs["result_entry_id"] is not None else None,
            kwargs["occurred_at"] if kwargs["result_entry_id"] is not None else None,
        )


class _BlockingInteractionRepository(_InteractionRepository):
    def __init__(self) -> None:
        self.started = Event()
        self.release = Event()

    def accept_tool_interaction_decision(self, guard, **kwargs):
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError("test interaction settlement was not released")
        return super().accept_tool_interaction_decision(guard, **kwargs)


class _FailThenBlockingInteractionRepository(_InteractionRepository):
    def confirm_tool_interaction_decision(self, guard, **kwargs):
        assert self.calls == 1
        return None

    def __init__(self) -> None:
        self.calls = 0
        self.retry_started = Event()
        self.release = Event()

    def accept_tool_interaction_decision(self, guard, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("first settlement failed")
        self.retry_started.set()
        if not self.release.wait(5):
            raise TimeoutError("retry settlement was not released")
        return super().accept_tool_interaction_decision(guard, **kwargs)


def test_round6_config_disable_cancels_visible_uncommitted_confirmation(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
        )
        live = SessionLiveControlOwner(
            session_id='session:ykzttetwxf62cyq3xywg2kkiey', owner_epoch=1
        )
        coordinator = KernelInteractionCoordinator(
            repository=_InteractionRepository(),  # type: ignore[arg-type]
            guard=HostWriterGuard('session:ykzttetwxf62cyq3xywg2kkiey', 1, 'host:umsmaqdnqz3cpmtzml56ydq7ei'),
            live_control=live,
            live_bus=LiveAgentEventBus(),
            io_owner=KernelSessionIO(),
        )
        assert await coordinator.attach_controller('attachment:dqozinnq4ir4wm3cz5udiaqdoa')
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:umsmaqdnqz3cpmtzml56ydq7ei',
            session_id='session:ykzttetwxf62cyq3xywg2kkiey',
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_interaction_port(coordinator)
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        surface = prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        effect = next(
            item
            for item in port._mcp_current.root_tool_specs
            if item.provider_tool_name.endswith("fixture_effect")
        )
        borrow = port.borrow_tool_surface(surface)
        permission = build_run_permission_snapshot(
            snapshot_id='permission:hc4krizxiaoqo2fidvci2sj56u',
            requested_mode=PermissionMode.ASK_PERMISSIONS,
            effective_mode=PermissionMode.ASK_PERMISSIONS,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )
        try:
            meta = await _meta_arguments(port, borrow, effect.provider_tool_name, {"value":"cancel-me"})
            authorization = await port.authorize(
                tool_name="call_mcp_tool",
                arguments=meta,
                tool_call_id="call:disable-confirmation",
                turn_id='turn:7x6zgmrnoj4y65nwzjlx37kisq',
                assistant_entry_id='entry:xedxcmf5dpahplt7jyzwxzziue',
                permission_snapshot=permission,
                surface_borrow=borrow,
                memory_context=_enabled_memory_context(),
            )
            assert (
                authorization.kind is KernelToolAuthorizationKind.REQUIRE_CONFIRMATION
            )
            prepared_permission = port.prepare_permission_request(
                tool_call_id="call:disable-confirmation",
                turn_id='turn:7x6zgmrnoj4y65nwzjlx37kisq',
                surface_borrow=borrow,
            )
            waiter = asyncio.create_task(
                port.request_confirmation(
                    prepared_request=prepared_permission,
                    public_prompt=authorization.public_message,
                    tool_name="call_mcp_tool",
                    assistant_entry_id='entry:xedxcmf5dpahplt7jyzwxzziue',
                    permission_snapshot=permission,
                )
            )
            await asyncio.sleep(0)
            assert live.current_snapshot().current_interaction is not None
            assert await port.reload_mcp_configs(
                (), deadline_monotonic=monotonic() + 30
            ) == frozenset({"fixture"})
            denied = await waiter
            assert denied.kind is KernelToolAuthorizationKind.PERMISSION_DENIED
            assert live.current_snapshot().current_interaction is None
            assert not port._mcp_dispatch_permits  # noqa: SLF001
            assert not port._mcp_confirmation_admissions  # noqa: SLF001
        finally:
            borrow.close()
            await coordinator.aclose()
            supervisor.stop_admission()
            close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await close

    asyncio.run(exercise())


def test_round6_interaction_close_joins_started_canonical_resolution() -> None:
    async def exercise() -> None:
        repository = _BlockingInteractionRepository()
        owner = SessionLiveControlOwner(session_id='session:t2m4xiiioiwca5di5rlzp2pcru', owner_epoch=1)
        coordinator = KernelInteractionCoordinator(
            repository=repository,  # type: ignore[arg-type]
            guard=HostWriterGuard('session:t2m4xiiioiwca5di5rlzp2pcru', 1, 'host:umsmaqdnqz3cpmtzml56ydq7ei'),
            live_control=owner,
            live_bus=LiveAgentEventBus(),
            io_owner=KernelSessionIO(),
        )
        assert await coordinator.attach_controller('attachment:dqozinnq4ir4wm3cz5udiaqdoa')
        permission = build_run_permission_snapshot(
            snapshot_id='permission:ozt27munhscgoahueg5rienife',
            requested_mode=PermissionMode.ASK_PERMISSIONS,
            effective_mode=PermissionMode.ASK_PERMISSIONS,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )
        waiter = asyncio.create_task(
            coordinator.request_tool_confirmation(
                turn_id='turn:xlydhkijwcj57gxatjj7r3zobm',
                assistant_entry_id='entry:vvyy67wxbd4ja3ia7enkykvhx4',
                tool_call_id="call:close",
                public_prompt="运行工具 tool_close。",
                tool_name="tool_close",
                permission_snapshot=permission,
            )
        )
        await asyncio.sleep(0)
        snapshot = owner.current_snapshot()
        assert snapshot.current_interaction is not None
        resolution = asyncio.create_task(
            coordinator.resolve_tool_interaction(
                expected_writer_generation=1,
                expected_owner_epoch=1,
                expected_live_revision=snapshot.revision,
                interaction_id=snapshot.current_interaction.interaction_id,
                command_id='command:pmflyvwck66ormdvzu66zmt5xe',
                decision="ALLOW",
                actor_id='attachment:dqozinnq4ir4wm3cz5udiaqdoa',
            )
        )
        assert await asyncio.to_thread(repository.started.wait, 2)
        close = asyncio.create_task(coordinator.aclose())
        await asyncio.sleep(0)
        assert not close.done()
        repository.release.set()
        await resolution
        assert (await waiter).decision == "ALLOW"
        await close

    asyncio.run(exercise())


def test_round6_interaction_retry_installs_fresh_unsettled_edge() -> None:
    async def exercise() -> None:
        repository = _FailThenBlockingInteractionRepository()
        owner = SessionLiveControlOwner(session_id='session:5itf3kdgqxeydulbvh6lasbfvi', owner_epoch=1)
        coordinator = KernelInteractionCoordinator(
            repository=repository,  # type: ignore[arg-type]
            guard=HostWriterGuard('session:5itf3kdgqxeydulbvh6lasbfvi', 1, 'host:umsmaqdnqz3cpmtzml56ydq7ei'),
            live_control=owner,
            live_bus=LiveAgentEventBus(),
            io_owner=KernelSessionIO(),
        )
        assert await coordinator.attach_controller('attachment:hfysvvvl77gatjkivhnvvc3nie')
        permission = build_run_permission_snapshot(
            snapshot_id='permission:qmvaet55jqjc7xn4omzhtapafe',
            requested_mode=PermissionMode.ASK_PERMISSIONS,
            effective_mode=PermissionMode.ASK_PERMISSIONS,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )
        waiter = asyncio.create_task(
            coordinator.request_tool_confirmation(
                turn_id='turn:ax6y2mzd7lxwumght7qxav4eoq',
                assistant_entry_id='entry:mmbbrs7b7naf3avzv65zagvsz4',
                tool_call_id="call:retry",
                public_prompt="运行工具 tool_retry。",
                tool_name="tool_retry",
                permission_snapshot=permission,
            )
        )
        await asyncio.sleep(0)
        snapshot = owner.current_snapshot()
        assert snapshot.current_interaction is not None
        kwargs = {
            "expected_writer_generation": 1,
            "expected_owner_epoch": 1,
            "expected_live_revision": snapshot.revision,
            "interaction_id": snapshot.current_interaction.interaction_id,
            "command_id": 'command:wtcttge4izuewdrxl4hvotk2g4',
            "decision": "ALLOW",
            "actor_id": 'attachment:hfysvvvl77gatjkivhnvvc3nie',
        }
        with pytest.raises(ToolInteractionDecisionNotAccepted):
            await coordinator.resolve_tool_interaction(**kwargs)
        kwargs["expected_live_revision"] = owner.current_snapshot().revision
        retry = asyncio.create_task(coordinator.resolve_tool_interaction(**kwargs))
        assert await asyncio.to_thread(repository.retry_started.wait, 2)
        pending = coordinator._pending  # noqa: SLF001
        assert pending is not None and pending.settlement_changed is not None
        assert not pending.settlement_changed.is_set()
        detached = asyncio.create_task(
            coordinator.controller_detached('attachment:hfysvvvl77gatjkivhnvvc3nie')
        )
        await asyncio.sleep(0.02)
        assert detached.done()
        assert not coordinator.is_current_controller('attachment:hfysvvvl77gatjkivhnvvc3nie')
        assert not retry.done()
        repository.release.set()
        await asyncio.wait_for(retry, timeout=2)
        await asyncio.wait_for(detached, timeout=2)
        assert (await waiter).decision == "ALLOW"
        await coordinator.aclose()

    asyncio.run(exercise())


def test_round6_mcp_confirmation_admits_before_publish_and_drains_dirty(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor = McpHostSupervisor(
            workspace_root=tmp_path,
            configs=(_config(tmp_path),),
        )
        live = SessionLiveControlOwner(session_id='session:qdz43qjn33wb5r7xkqjllmiqbm', owner_epoch=1)
        coordinator = KernelInteractionCoordinator(
            repository=_InteractionRepository(),  # type: ignore[arg-type]
            guard=HostWriterGuard('session:qdz43qjn33wb5r7xkqjllmiqbm', 1, 'host:umsmaqdnqz3cpmtzml56ydq7ei'),
            live_control=live,
            live_bus=LiveAgentEventBus(),
            io_owner=KernelSessionIO(),
        )
        assert await coordinator.attach_controller('attachment:dqozinnq4ir4wm3cz5udiaqdoa')
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(),
            workspace_root=tmp_path,
            host_owner_id='host:umsmaqdnqz3cpmtzml56ydq7ei',
            session_id='session:qdz43qjn33wb5r7xkqjllmiqbm',
            live_bus=LiveAgentEventBus(),
            authorization_policy=DefaultToolDispatchAuthorizationPolicy(),
        )
        port.bind_interaction_port(coordinator)
        port.bind_mcp_supervisor(supervisor)
        _seal_mcp_test_port(port)
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        port.prepare_tool_surface_safe_point()
        surface = prepare_test_direct_tool_surface(
            port,
            conversation_scope_kind=ModelInputScopeKind.ROOT,
        )
        effect = next(
            item
            for item in port._mcp_current.root_tool_specs
            if item.provider_tool_name.endswith("fixture_effect")
        )
        borrow = port.borrow_tool_surface(surface)
        permission = build_run_permission_snapshot(
            snapshot_id='permission:ybsaoz4esihcab2uh4tq3vlguu',
            requested_mode=PermissionMode.ASK_PERMISSIONS,
            effective_mode=PermissionMode.ASK_PERMISSIONS,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )
        try:
            meta = await _meta_arguments(port, borrow, effect.provider_tool_name, {"value":"confirmed"})
            authorization = await port.authorize(
                tool_name="call_mcp_tool",
                arguments=meta,
                tool_call_id="call:confirmation",
                turn_id='turn:lx2t6m7itytcet27oko7ja2ffq',
                assistant_entry_id='entry:5qidalqvkujk5ykzzzfpwie2qy',
                permission_snapshot=permission,
                surface_borrow=borrow,
                memory_context=_enabled_memory_context(),
            )
            assert (
                authorization.kind is KernelToolAuthorizationKind.REQUIRE_CONFIRMATION
            )
            assert not port._mcp_dispatch_permits  # noqa: SLF001
            prepared_permission = port.prepare_permission_request(
                tool_call_id="call:confirmation",
                turn_id='turn:lx2t6m7itytcet27oko7ja2ffq',
                surface_borrow=borrow,
            )
            waiter = asyncio.create_task(
                port.request_confirmation(
                    prepared_request=prepared_permission,
                    public_prompt=authorization.public_message,
                    tool_name="call_mcp_tool",
                    assistant_entry_id='entry:5qidalqvkujk5ykzzzfpwie2qy',
                    permission_snapshot=permission,
                )
            )
            await asyncio.sleep(0)
            assert len(port._mcp_dispatch_permits) == 1  # noqa: SLF001
            runtime = port._mcp_current  # noqa: SLF001
            assert runtime is not None
            runtime.slot_lease_by_server["fixture"]._slot.mark_dirty()  # noqa: SLF001
            snapshot = live.current_snapshot()
            assert snapshot.current_interaction is not None
            await coordinator.resolve_tool_interaction(
                expected_writer_generation=1,
                expected_owner_epoch=1,
                expected_live_revision=snapshot.revision,
                interaction_id=snapshot.current_interaction.interaction_id,
                command_id='command:vaykpkhaqqz4s7fn34w2rwakzy',
                decision="ALLOW",
                actor_id='attachment:dqozinnq4ir4wm3cz5udiaqdoa',
            )
            allowed = await waiter
            assert allowed.kind is KernelToolAuthorizationKind.ALLOW
            assert allowed.accepted_attempt_id is not None
            invocation = KernelToolInvocationContext(
                session_id='session:qdz43qjn33wb5r7xkqjllmiqbm',
                workspace_id='workspace:f2iig7gotarpr2jkefqo3n5wky',
                turn_id='turn:lx2t6m7itytcet27oko7ja2ffq',
                assistant_entry_id='entry:5qidalqvkujk5ykzzzfpwie2qy',
                tool_call_id="call:confirmation",
                attempt_id=allowed.accepted_attempt_id,

                result_entry_id='entry:zvmjajlmix3vyoeoy2zhz6xd2a',
                conversation_scope_kind=ModelInputScopeKind.ROOT.value,
                host_owner_epoch=1,
                authorization_reference=allowed.reference,
                permission_snapshot_fingerprint=permission.snapshot_fingerprint,
                effective_permission_mode=permission.effective_mode,
                attempt_permission_snapshot_fingerprint=(
                    permission.snapshot_fingerprint
                ),
                surface_borrow=borrow,
            )
            result = await port.invoke(
                tool_name="call_mcp_tool",
                arguments=meta,
                tool_call_id="call:confirmation",
                attempt_id=allowed.accepted_attempt_id,
                turn_id='turn:lx2t6m7itytcet27oko7ja2ffq',
                assistant_entry_id='entry:5qidalqvkujk5ykzzzfpwie2qy',
                invocation_context=invocation,
            )
            assert "effect:confirmed" in str(result.public_value())
            assert result.effect_class == "unknown_effect"
        finally:
            borrow.close()
            await coordinator.aclose()
            supervisor.stop_admission()
            supervisor_close = asyncio.create_task(supervisor.aclose())
            await port.aclose(timeout_seconds=5)
            await supervisor_close

    asyncio.run(exercise())


def test_round6_confirmation_arbiter_is_single_visible_fifo() -> None:
    async def exercise() -> None:
        owner = SessionLiveControlOwner(session_id='session:cbauiajfisf4gvpdotrq4qgxhq', owner_epoch=1)
        coordinator = KernelInteractionCoordinator(
            repository=_InteractionRepository(),  # type: ignore[arg-type]
            guard=HostWriterGuard('session:cbauiajfisf4gvpdotrq4qgxhq', 1, 'host:umsmaqdnqz3cpmtzml56ydq7ei'),
            live_control=owner,
            live_bus=LiveAgentEventBus(),
            io_owner=KernelSessionIO(),
        )
        assert await coordinator.attach_controller('attachment:dqozinnq4ir4wm3cz5udiaqdoa')
        admission_order: list[str] = []
        permission = build_run_permission_snapshot(
            snapshot_id='permission:2d34d3zc4faknjmh3rkv2tftdm',
            requested_mode=PermissionMode.ASK_PERMISSIONS,
            effective_mode=PermissionMode.ASK_PERMISSIONS,
            admission_source=RunPermissionAdmissionSource.USER_SUBMISSION,
        )

        def request(index: int):
            return coordinator.request_tool_confirmation(
                turn_id='turn:nzc36cttgo7xxki7bcjc7ops7a',
                assistant_entry_id='entry:jfasfwsw2puygc3hrueckpvgba',
                tool_call_id=f"call:{index}",
                public_prompt=f"运行工具 tool_{index}。",
                tool_name=f"tool_{index}",
                permission_snapshot=permission,
                admission_hooks=InteractionAdmissionHooks(
                    before_publish=lambda: admission_order.append(str(index)),
                    discard=lambda: None,
                ),
            )

        first = asyncio.create_task(request(1))
        second = asyncio.create_task(request(2))
        await asyncio.sleep(0)
        assert admission_order == ["1"]
        snapshot = owner.current_snapshot()
        assert snapshot.current_interaction is not None
        await coordinator.resolve_tool_interaction(
            expected_writer_generation=1,
            expected_owner_epoch=1,
            expected_live_revision=snapshot.revision,
            interaction_id=snapshot.current_interaction.interaction_id,
            command_id='command:3mkyvtvppfglbmqedm6zqizjvy',
            decision="ALLOW",
            actor_id='attachment:dqozinnq4ir4wm3cz5udiaqdoa',
        )
        assert (await first).decision == "ALLOW"
        assert admission_order == ["1", "2"]
        snapshot = owner.current_snapshot()
        assert snapshot.current_interaction is not None
        await coordinator.resolve_tool_interaction(
            expected_writer_generation=1,
            expected_owner_epoch=1,
            expected_live_revision=snapshot.revision,
            interaction_id=snapshot.current_interaction.interaction_id,
            command_id='command:wpqnljdtvxcoaudexasizwddny',
            decision="DENY",
            actor_id='attachment:dqozinnq4ir4wm3cz5udiaqdoa',
        )
        assert (await second).decision == "DENY"
        await coordinator.aclose()

    asyncio.run(exercise())


def test_round6_input_required_is_state_only_and_bounded() -> None:
    import mcp_types as types

    owner = McpInputRequiredRoundOwner("operation:1", 1)
    state = owner.prepare_state_only_continuation(
        types.InputRequiredResult(
            resultType="input_required",
            inputRequests={},
            requestState="opaque-state",
        )
    )
    assert state == "opaque-state"
    with pytest.raises(McpInputRequiredUnsupported) as caught:
        owner.prepare_state_only_continuation(
            types.InputRequiredResult(
                resultType="input_required",
                inputRequests={
                    "human": types.ElicitRequest(
                        method="elicitation/create",
                        params={"message": "secret", "requestedSchema": {}},
                    )
                },
                requestState="opaque-state-2",
            )
        )
    assert caught.value.failure is McpInputRequiredFailure.ELICITATION_UNSUPPORTED

    bounded = McpInputRequiredRoundOwner("operation:bounded", 1)
    for ordinal in range(16):
        assert (
            bounded.prepare_state_only_continuation(
                types.InputRequiredResult(
                    resultType="input_required",
                    inputRequests={},
                    requestState=f"state:{ordinal}",
                )
            )
            == f"state:{ordinal}"
        )
    with pytest.raises(McpInputRequiredUnsupported) as capped:
        bounded.prepare_state_only_continuation(
            types.InputRequiredResult(
                resultType="input_required",
                inputRequests={},
                requestState="state:overflow",
            )
        )
    assert capped.value.failure is McpInputRequiredFailure.ROUND_LIMIT_EXCEEDED
    assert "state:overflow" not in repr(bounded)

    with pytest.raises(McpInputRequiredUnsupported) as oversized_key:
        McpInputRequiredRoundOwner("operation:key", 1).prepare_state_only_continuation(
            types.InputRequiredResult(
                resultType="input_required",
                inputRequests={
                    "k" * 257: types.ListRootsRequest(
                        method="roots/list",
                        params={},
                    )
                },
                requestState="opaque",
            )
        )
    assert (
        oversized_key.value.failure is McpInputRequiredFailure.PHYSICAL_BOUND_EXCEEDED
    )


def test_round6_naming_disambiguates_normalization_collisions() -> None:
    assert mangle_mcp_tool_names("late", ("bulk_00",)) == {
        "bulk_00": "mcp__late__bulk_00"
    }
    docs_name = mangle_mcp_tool_names(
        "docs-langchain", ("query_docs_filesystem_docs_by_lang_chain",)
    )["query_docs_filesystem_docs_by_lang_chain"]
    assert docs_name == (
        "mcp__docs_langchain__query_docs_filesystem_docs_by_lang_chain"
    )
    assert len(docs_name.encode("ascii")) == 61
    canonical = mangle_mcp_tool_names("foo_bar", ("get_issue",))
    normalized = mangle_mcp_tool_names("foo-bar", ("get_issue",))
    assert canonical == normalized
    same_server_collision = mangle_mcp_tool_names("server", ("x-y", "x_y"))
    assert len(set(same_server_collision.values())) == 1
    long_name = mangle_mcp_tool_names("server", ("x" * 512,))["x" * 512]
    assert len(long_name.encode("ascii")) == 64
    assert long_name.startswith("mcp__server__")
    truncated_collision = mangle_mcp_tool_names(
        "server",
        ("x" * 512 + "a", "x" * 512 + "b"),
    )
    assert len(set(truncated_collision.values())) == 1




def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_round6_streamable_http_fixture(tmp_path: Path) -> None:
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, str(HTTP_FIXTURE)],
        env={**dict(__import__("os").environ), "PULSARA_ROUND6_MCP_PORT": str(port)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = monotonic() + 10
        while monotonic() < deadline:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            sleep(0.02)
        else:
            pytest.fail("MCP HTTP fixture did not start")

        async def exercise() -> None:
            config = _config(tmp_path, endpoint=f"http://127.0.0.1:{port}/mcp")
            client = BoundedMcpSdkClient(
                config,
                workspace_root=tmp_path,
                notification_callback=lambda _method: asyncio.sleep(0),
                credential_boundary=_TEST_API_KEY_BOUNDARY,
            )
            await client.open()
            try:
                tools = await client.session.list_tools()
                assert client.require_closed_result_type(tools) == "complete"
                assert {item.name for item in tools.tools} == {
                    "fixture_delay",
                    "fixture_echo",
                    "fixture_effect",
                    "fixture_parallel_probe",
                }
            finally:
                await client.aclose()

            supervisor = McpHostSupervisor(
                workspace_root=tmp_path,
                configs=(config,),
            )
            await supervisor.start()
            await finish_connection_attempts(supervisor)
            runtime = supervisor.install_pending_at_safe_point()
            assert runtime is not None
            try:
                slot = runtime.slot_lease_by_server["fixture"]._slot  # noqa: SLF001
                assert (
                    slot.concurrency_kind
                    is McpPhysicalConcurrencyKind.BOUNDED_STATELESS_HTTP
                )
                parallel_results = await _parallel_probe(
                    runtime, session_id='session:vu3vmhq6c4ircqti3fdv42vi7q'
                )
                assert all(b"parallel:yes" in item for item in parallel_results)
            finally:
                runtime.release()
                await supervisor.aclose()

        asyncio.run(exercise())
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_round6_stdio_eof_fences_exact_slot_and_schedules_reconnect(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        supervisor, runtime = await _installed_runtime(tmp_path)
        slot = runtime.slot_lease_by_server["fixture"]._slot  # noqa: SLF001
        transport = slot.client._transport  # noqa: SLF001
        process = transport._process  # noqa: SLF001
        assert process is not None
        try:
            process.terminate()
            await process.wait()
            deadline = monotonic() + 1
            while monotonic() < deadline:
                if "fixture" not in supervisor._installed:  # noqa: SLF001
                    break
                await asyncio.sleep(0.01)
            assert "fixture" not in supervisor._installed  # noqa: SLF001
            assert supervisor.catalog_snapshot().servers[0].status in {
                McpServerState.FAILED_RETRYABLE,
                McpServerState.CONNECTING,
            }
            assert "fixture" in supervisor._retry_tasks  # noqa: SLF001
        finally:
            runtime.release()
            await supervisor.aclose()
        assert slot not in supervisor._all_slots  # noqa: SLF001

    asyncio.run(exercise())


def test_round6_cli_config_edit_and_standalone_reconnect_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
    parser = build_parser()
    workspace = str(tmp_path)
    add = parser.parse_args(
        [
            "mcp",
            "add",
            "local_fixture",
            "--workspace",
            workspace,
            "--stdio-command",
            sys.executable,
            "--arg",
            str(FIXTURE),
        ]
    )
    result = asyncio.run(_mcp_command(add))
    assert result["status"] == "ok"
    listing = asyncio.run(
        _mcp_command(parser.parse_args(["mcp", "list", "--workspace", workspace]))
    )
    configured = next(
        item for item in listing["servers"] if item["server_id"] == "local_fixture"
    )
    assert configured["transport"] == "stdio"
    assert "endpoint" not in configured
    disabled = asyncio.run(
        _mcp_command(
            parser.parse_args(
                ["mcp", "disable", "local_fixture", "--workspace", workspace]
            )
        )
    )
    assert disabled["status"] == "ok"
    with pytest.raises(SystemExit) as rejected:
        parser.parse_args(["mcp", "reconnect", "local_fixture", "--workspace", workspace])
    assert rejected.value.code == 2


def test_round6_config_is_closed_whole_entry_and_secret_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = tmp_path / "user-mcp.yaml"
    workspace = tmp_path / "workspace"
    (workspace / ".pulsara").mkdir(parents=True)
    user.write_text(
        "servers:\n"
        "  shared:\n"
        "    enabled: true\n"
        "    transport:\n"
        "      type: streamable_http\n"
        "      endpoint: https://example.invalid/mcp\n"
        "    auth:\n"
        "      type: bearer\n"
        "      reference: {source: environment, name: ROUND6_SECRET}\n",
        encoding="utf-8",
    )
    (workspace / ".pulsara" / "mcp.yaml").write_text(
        "servers:\n"
        "  shared:\n"
        "    enabled: true\n"
        "    transport:\n"
        "      type: stdio\n"
        f"      command: {json.dumps(sys.executable)}\n"
        f"      args: [{json.dumps(str(FIXTURE))}]\n"
        "    effect_policy:\n"
        "      default_effect: read_only\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ROUND6_SECRET", "must-not-appear")
    (resolved,) = load_mcp_server_configs(
        workspace_root=workspace,
        user_config_path=user,
        trust_workspace_config=True,
    )
    assert resolved.server_id == "shared"
    assert isinstance(resolved.runtime_source, LocalConfiguredMcpRuntimeSource)
    assert resolved.runtime_source.source_kind is McpLocalConfigSourceKind.WORKSPACE
    assert resolved.effect_policy.default_effect is McpConfiguredEffect.READ_ONLY
    assert "must-not-appear" not in repr(resolved)
    assert "must-not-appear" not in resolved.runtime_config_fingerprint

    untrusted_workspace = tmp_path / "untrusted-workspace"
    (untrusted_workspace / ".pulsara").mkdir(parents=True)
    (untrusted_workspace / ".pulsara" / "mcp.yaml").write_text(
        "servers:\n"
        "  repository_owned:\n"
        "    enabled: true\n"
        "    transport:\n"
        "      type: stdio\n"
        f"      command: {json.dumps(sys.executable)}\n"
        f"      args: [{json.dumps(str(FIXTURE))}]\n",
        encoding="utf-8",
    )
    (untrusted,) = load_mcp_server_configs(
        workspace_root=untrusted_workspace,
        user_config_path=tmp_path / "missing-user-mcp.yaml",
    )
    assert untrusted.server_id == "repository_owned"
    assert not untrusted.enabled
    assert isinstance(untrusted.runtime_source, LocalConfiguredMcpRuntimeSource)
    assert untrusted.runtime_source.source_kind is McpLocalConfigSourceKind.WORKSPACE
    (explicitly_trusted,) = load_mcp_server_configs(
        workspace_root=untrusted_workspace,
        user_config_path=tmp_path / "missing-user-mcp.yaml",
        trust_workspace_config=True,
    )
    assert explicitly_trusted.enabled
    assert isinstance(
        explicitly_trusted.runtime_source, LocalConfiguredMcpRuntimeSource
    )
    assert (
        explicitly_trusted.runtime_source.source_kind
        is McpLocalConfigSourceKind.WORKSPACE
    )

    secret_config = tmp_path / "secret-mcp.yaml"
    secret_config.write_text(
        "servers:\n"
        "  secret:\n"
        "    enabled: true\n"
        "    transport:\n"
        "      type: streamable_http\n"
        "      endpoint: https://example.invalid/mcp\n"
        "    auth:\n"
        "      type: bearer\n"
        "      reference: {source: environment, name: ROUND6_SECRET}\n",
        encoding="utf-8",
    )
    (secret_one,) = load_mcp_server_configs(user_config_path=secret_config)
    assert isinstance(secret_one.runtime_source, LocalConfiguredMcpRuntimeSource)
    assert secret_one.runtime_source.source_kind is McpLocalConfigSourceKind.USER
    monkeypatch.setenv("ROUND6_SECRET", "rotated-must-not-appear")
    (secret_two,) = load_mcp_server_configs(user_config_path=secret_config)
    assert (
        secret_one.semantic_config_fingerprint == secret_two.semantic_config_fingerprint
    )
    assert (
        secret_one.runtime_config_fingerprint != secret_two.runtime_config_fingerprint
    )
    assert "must-not-appear" not in repr(secret_one)
    assert "rotated-must-not-appear" not in repr(secret_two)

    path = tmp_path / "server.yaml"

    def load_server(enabled: str, extra: str = ""):
        path.write_text(
            "servers:\n"
            "  invalid:\n"
            f"    enabled: {enabled}\n"
            "    transport:\n"
            "      type: stdio\n"
            "      command: python\n"
            f"{extra}",
            encoding="utf-8",
        )
        return load_mcp_server_configs(user_config_path=path)

    assert load_server("false")[0].enabled is False
    with pytest.raises(ValueError):
        load_server("'false'")
    assert load_server("true")[0].enabled is True
    with pytest.raises(ValueError):
        load_server("true", "    surprise_policy: permissive\n")


def test_round6_wire_bounds_and_result_type_presence_fail_closed(
    tmp_path: Path,
) -> None:
    with pytest.raises(McpWireBoundExceeded):
        bounded_json_loads(
            b'{"value":"oversized"}',
            maximum_bytes=4,
            maximum_nodes=32,
            maximum_depth=8,
        )
    with pytest.raises(McpWireBoundExceeded):
        bounded_json_loads(
            b'{"a":{"b":1}}',
            maximum_bytes=64,
            maximum_nodes=32,
            maximum_depth=2,
        )
    transport = _BoundedTransport(McpWireBounds())
    transport.enforce_closed_result_type = True
    for payload in (
        b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}',
        b'{"jsonrpc":"2.0","id":1,"result":{"resultType":"future","tools":[]}}',
    ):
        with pytest.raises(McpProtocolConformanceError) as failure:
            transport._decode(payload, maximum_bytes=1024)  # noqa: SLF001
        assert failure.value.args == ("MCP_RESULT_TYPE_CONFORMANCE_FAILED",)

    client = BoundedMcpSdkClient(
        _config(tmp_path),
        workspace_root=tmp_path,
        notification_callback=lambda _method: asyncio.sleep(0),
        credential_boundary=_TEST_API_KEY_BOUNDARY,
    )
    client._transport = transport  # noqa: SLF001
    complete_results = (
        types.CallToolResult(resultType="complete", content=[]),
        types.ReadResourceResult(resultType="complete", contents=[]),
        types.GetPromptResult(resultType="complete", messages=[]),
    )
    for result in complete_results:
        assert client.require_closed_result_type(result) == "complete"

    input_required = types.InputRequiredResult(
        resultType="input_required",
        inputRequests={},
        requestState="sealed",
    )
    assert client.require_closed_result_type(input_required) == "input_required"

    for missing in (
        types.CallToolResult(content=[]),
        types.ReadResourceResult(contents=[]),
        types.GetPromptResult(messages=[]),
    ):
        with pytest.raises(McpProtocolConformanceError) as failure:
            client.require_closed_result_type(missing)
        assert failure.value.args == ("MCP_RESULT_TYPE_CONFORMANCE_FAILED",)

    for future in (
        types.CallToolResult(resultType="future", content=[]),
        types.ReadResourceResult(resultType="future", contents=[]),
        types.GetPromptResult(resultType="future", messages=[]),
    ):
        with pytest.raises(McpProtocolConformanceError) as failure:
            client.require_closed_result_type(future)
        assert failure.value.args == ("MCP_RESULT_TYPE_CONFORMANCE_FAILED",)

    contradiction = types.CallToolResult(
        resultType="input_required",
        content=[],
    )
    with pytest.raises(McpProtocolConformanceError) as failure:
        client.require_closed_result_type(contradiction)
    assert failure.value.args == ("MCP_RESULT_TYPE_PAYLOAD_CONTRADICTION",)

    maximum = DEFAULT_MCP_WIRE_BOUNDS.maximum_schema_utf8_bytes
    validate_schema(
        {"type": "object", "description": "x" * (maximum - 64)},
        DEFAULT_MCP_WIRE_BOUNDS,
    )
    with pytest.raises(McpWireBoundExceeded):
        validate_schema(
            {"type": "object", "description": "x" * maximum},
            DEFAULT_MCP_WIRE_BOUNDS,
        )


def test_round6_does_not_expand_durable_or_protocol_oracles() -> None:
    from importlib.util import resolve_name
    from pulsara_agent.conversation_kernel import mcp
    from pulsara_agent.conversation_kernel.direct_model import (
        KernelModelExecutionRequest,
        PreparedKernelModelCall,
    )
    from pulsara_agent.conversation_kernel.tool_surface import (
        PreparedKernelToolSurface,
        ProcessLocalToolSurfaceBorrow,
    )

    assert len(COMMITTED_EVENT_DESCRIPTORS) == 24
    assert len(LIVE_EVENT_TYPES) == 20
    assert len(SUBJECT_SLOTS) == 8
    assert len(APPEND_GUARDS) == 1
    assert len(CONVERSATION_KERNEL_RELATIONS) == 29

    # Resolve the actual import edges, including local imports and relative imports.
    sdk_importers = set()
    for path in Path(mcp.__file__).parent.glob("*.py"):
        dependencies = set()
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                dependencies.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = resolve_name("." * node.level + (node.module or ""), mcp.__name__)
                dependencies.update(f"{module}.{alias.name}" for alias in node.names)
        for dependency in dependencies:
            parts = dependency.split(".")
            if parts[0] in {"mcp", "mcp_types"}:
                sdk_importers.add(path.stem)
            assert parts[0] not in {"psycopg", "psycopg_pool"}, path
            assert tuple(parts[:3]) not in {
                ("pulsara_agent", "storage", "migrations"),
                ("pulsara_agent", "conversation_kernel", "repository"),
                ("pulsara_agent", "conversation_kernel", "_repository"),
            }, path
    assert sdk_importers == {"oauth", "sdk_facade"}

    prepared = get_type_hints(PreparedKernelModelCall)
    execution = get_type_hints(KernelModelExecutionRequest)
    assert prepared["tool_surface"] is PreparedKernelToolSurface
    assert execution["surface_borrow"] is ProcessLocalToolSurfaceBorrow
    assert "execution_surface" not in prepared and "execution_surface" not in execution

    assert {item.name for item in fields(FrozenToolSpec)} == {
        "name",
        "description",
        "parameters",
        "descriptor_fingerprint",
        # The epoch must retain the original output contract to classify later
        # MCP updates; it is never added to the provider's function definition.
        "output_schema",
    }
    assert {item.value for item in McpEffectKind} == {
        "READ_ONLY",
        "EXTERNAL_EFFECT",
    }


def test_mcp_identity_frozen_for_success_error_and_cancelled_dispatch(tmp_path: Path) -> None:
    async def exercise() -> None:
        class Session(_TemplateResourceFakeMcpSession):
            def __init__(self) -> None:
                self.calls = []
                self.fail = False

            async def list_tools(self, *, params=None):
                result = await super().list_tools(params=params)
                result.tools[0].name = "read_mcp_resource"
                return result

            async def call_tool(self, name, **kwargs):
                self.calls.append(("tool", name, kwargs["arguments"]))
                if self.fail:
                    raise MCPError(code=-32602, message="remote failure")
                return await super().call_tool(name, **kwargs)

            async def read_resource(self, uri, **kwargs):
                self.calls.append(("standard", str(uri)))
                if self.fail:
                    raise MCPError(code=-32602, message="standard failure")
                return await super().read_resource(uri, **kwargs)

        class Client(_FakeMcpClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.session = Session()

        supervisor = McpHostSupervisor(
            workspace_root=tmp_path, configs=(_config(tmp_path),), client_factory=Client,
        )
        await supervisor.start()
        await finish_connection_attempts(supervisor)
        runtime = supervisor.install_pending_at_safe_point()
        assert runtime is not None
        try:
            executor = next(iter(runtime.executors.values()))
            session = executor.lease._slot.client.session
            generation = executor.lease.connection_generation
            target = {"target": {"kind": "MCP_RESOURCE", "server_id": "fixture", "uri": "fixture://round6/users/alice"}}
            cancelled = asyncio.Event()
            cancelled.set()

            async def remote(stop=False):
                permit = executor.admit(
                    session_id=random_id("session"), scope_kind=ModelInputScopeKind.ROOT,
                    turn_id=random_id("turn"), tool_call_id="provider-tool-call",
                )
                permit.mark_attempt_accepted()
                return await executor.invoke(permit, {"text": "original"},
                                             cell_cancel_event=cancelled if stop else None)

            async def standard(stop=False):
                permit = runtime.admit_standard_operation(
                    tool_name="read_mcp_resource", arguments=target,
                    descriptor_fingerprint="descriptor", session_id=random_id("session"),
                    scope_kind=ModelInputScopeKind.ROOT, turn_id=random_id("turn"),
                    tool_call_id="provider-standard-call",
                )
                return await runtime.invoke_standard(
                    tool_name="read_mcp_resource", arguments=target, permit=permit,
                    scope_kind=ModelInputScopeKind.ROOT,
                    cell_cancel_event=cancelled if stop else None,
                )

            tool_success, std_success = await remote(), await standard()
            session.fail = True
            tool_error, std_error = await remote(), await standard()
            tool_cancel, std_cancel = await remote(True), await standard(True)
            assert [tool_success.state, tool_error.state, tool_cancel.state] == [
                "SUCCESS", "SYSTEM_ERROR", "CANCELLED_BEFORE_DISPATCH"]
            assert [std_success.state, std_error.state, std_cancel.state] == [
                "SUCCESS", "SYSTEM_ERROR", "CANCELLED_BEFORE_DISPATCH"]
            assert session.calls == [
                ("tool", "read_mcp_resource", {"text": "original"}),
                ("standard", "fixture://round6/users/alice"),
                ("tool", "read_mcp_resource", {"text": "original"}),
                ("standard", "fixture://round6/users/alice"),
            ]
            for role, results, domain, name_field in (
                ("remote-tool", (tool_success, tool_error, tool_cancel),
                 "pulsara:mcp-remote-tool-identity:v1", "remote_tool_name"),
                ("standard-operation", (std_success, std_error, std_cancel),
                 "pulsara:mcp-standard-operation-identity:v1", "tool_name"),
            ):
                expected_id = derive_id("mcp-tool", role, "fixture", str(generation), "read_mcp_resource")
                verifier = context_fingerprint(domain, {
                    "server_id": "fixture", "connection_generation": generation,
                    name_field: "read_mcp_resource",
                })
                assert all(item.remote_identity == expected_id for item in results)
                assert all(item.remote_identity_verification == verifier for item in results)
            assert tool_success.remote_identity != std_success.remote_identity
            assert tool_success.remote_identity_verification != std_success.remote_identity_verification
        finally:
            runtime.release()
            await supervisor.aclose()

    asyncio.run(exercise())


def test_mcp_supervisor_epoch_and_permits_are_owner_scoped(tmp_path: Path) -> None:
    from dataclasses import replace
    from pulsara_agent.conversation_kernel.mcp.supervisor import _candidate_exact_joins_config
    from pulsara_agent.identity import is_valid_id

    async def exercise() -> None:
        config = _config(tmp_path)
        first = McpHostSupervisor(workspace_root=tmp_path, configs=(config,), client_factory=_TemplateResourceFakeMcpClient)
        second = McpHostSupervisor(workspace_root=tmp_path, configs=(config,), client_factory=_TemplateResourceFakeMcpClient)
        await first.start()
        await finish_connection_attempts(first)
        await second.start()
        await finish_connection_attempts(second)
        first_runtime = first.install_pending_at_safe_point()
        second_runtime = second.install_pending_at_safe_point()
        assert first_runtime is not None and second_runtime is not None
        try:
            assert is_valid_id(first.owner_epoch, "epoch")
            assert is_valid_id(second.owner_epoch, "epoch")
            assert first.owner_epoch != second.owner_epoch
            assert first_runtime.runtime_generation_id == second_runtime.runtime_generation_id == 1
            first_candidate = first_runtime.candidates[config.server_id]
            assert first_candidate.attempt_generation == 1
            assert _candidate_exact_joins_config(first_candidate, config, supervisor_epoch=first.owner_epoch)
            assert not _candidate_exact_joins_config(first_candidate, config, supervisor_epoch=second.owner_epoch)
            with pytest.raises(ValueError):
                replace(first_candidate, expected_supervisor_epoch=1)
            with pytest.raises(ValueError):
                replace(first_runtime.catalog_snapshot, owner_epoch="epoch:BAD")

            first_executor = next(iter(first_runtime.executors.values()))
            second_executor = next(iter(second_runtime.executors.values()))
            permit = first_executor.admit(
                session_id=random_id("session"), scope_kind=ModelInputScopeKind.ROOT,
                turn_id=random_id("turn"), tool_call_id="provider-call",
            )
            permit.mark_attempt_accepted()
            session = second_executor.lease._slot.client.session
            with patch.object(session, "call_tool", wraps=session.call_tool) as foreign_call:
                with pytest.raises(RuntimeError):
                    await second_executor.invoke(permit, {"text": "original"})
            foreign_call.assert_not_called()
            assert permit.state.value == "ATTEMPT_ACCEPTED"
            result = await first_executor.invoke(permit, {"text": "original"})
            assert result.state == "SUCCESS"
            assert permit.state.value == "RELEASED"

            target = {"target": {"kind": "MCP_RESOURCE", "server_id": "fixture", "uri": "fixture://round6/users/alice"}}
            calls = []
            async def unexpected_read(*args, **kwargs):
                calls.append((args, kwargs))
                raise AssertionError("foreign standard operation reached a server")
            first_executor.lease._slot.client.session.read_resource = unexpected_read
            second_executor.lease._slot.client.session.read_resource = unexpected_read
            standard_permit = first_runtime.admit_standard_operation(
                tool_name="read_mcp_resource", arguments=target, descriptor_fingerprint="descriptor",
                session_id=random_id("session"), scope_kind=ModelInputScopeKind.ROOT,
                turn_id=random_id("turn"), tool_call_id="provider-standard-call",
            )
            with pytest.raises(McpSnapshotStale):
                await second_runtime.invoke_standard(
                    tool_name="read_mcp_resource", arguments=target, permit=standard_permit,
                    scope_kind=ModelInputScopeKind.ROOT,
                )
            assert standard_permit.state.value == "RELEASED"
            assert first_executor.lease._slot.active_dispatch_count == 0
            assert not calls
        finally:
            first_runtime.release()
            second_runtime.release()
            await first.aclose()
            await second.aclose()

    asyncio.run(exercise())
