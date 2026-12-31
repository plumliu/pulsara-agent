from __future__ import annotations

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from aiohttp import ClientSession, DummyCookieJar
import pytest
from unittest.mock import AsyncMock

from pulsara_agent import mcp_config
from tests.retrieval_fixtures import input_for
from pulsara_agent.capability.mcp_management import McpManagementConflict
from pulsara_agent.desktop_app import http_server as http_server_module
from pulsara_agent.desktop_app import session_controller as session_controller_module
from pulsara_agent.desktop_app import capability_projection as capability_projection_module
from pulsara_agent.desktop_app import session_capabilities as session_capabilities_module
from pulsara_agent.conversation_kernel.host import SessionControlRejected
from pulsara_agent.desktop_app.renderer_bridge import RendererBridge
from pulsara_agent.desktop_app.http_server import LocalHttpServer
from pulsara_agent.desktop_app.session_controller import LocalSessionController
from pulsara_agent.llm.model_catalog import ModelsDevCatalogClient
from pulsara_agent.llm.runtime import ModelRuntime
from pulsara_agent.settings import LocalSettingsStore
from pulsara_agent.capability.user_skill_config import (
    load_user_skill_config,
    set_user_skill_enabled,
)
from tests.support.model_config import test_model_runtime


def test_draining_rejects_data_get_without_entering_owners_and_keeps_health(tmp_path):
    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara")
        sessions = _Sessions()
        sessions.list_sessions = AsyncMock(side_effect=AssertionError("data owner entered while draining"))
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, sessions), bridge=cast(RendererBridge, _Bridge()),
            static_root=tmp_path, requested_port=0, is_ready=lambda: False,
            is_draining=lambda: True, **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession() as client:
                for path in ("/api/sessions", "/api/memories/projects", "/api/app/bootstrap"):
                    async with client.get(server.origin + path) as response:
                        assert response.status == 503
                        assert (await response.json())["error"]["code"] == "APPLICATION_DRAINING"
                async with client.get(server.origin + "/healthz") as response:
                    assert response.status == 200
                    assert (await response.json())["status"] == "draining"
            sessions.list_sessions.assert_not_awaited()
        finally:
            await server.aclose()
    asyncio.run(exercise())


def test_context_usage_http_reads_the_selected_session_without_a_command(
    tmp_path, monkeypatch
):
    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        sessions = _Sessions()
        payload = {
            "state": "ready",
            "connection_id": "selected",
            "input_tokens": 1000,
            "input_budget_tokens": 2000,
            "compaction_expected": False,
        }
        read = AsyncMock(return_value=payload)
        monkeypatch.setattr(sessions, "read_context_usage", read, raising=False)
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, sessions),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=tmp_path,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(
                headers={
                    "X-Pulsara-Connection-Id": "connection-1",
                    "X-Pulsara-Connection-Generation": "1",
                }
            ) as client:
                async with client.get(
                    f"{server.origin}/api/sessions/session:3qxtzxvijvgyee37kduym2gofi/context-usage"
                ) as response:
                    assert response.status == 200
                    assert await response.json() == payload
                read.assert_awaited_once_with('session:3qxtzxvijvgyee37kduym2gofi')
        finally:
            await server.aclose()

    asyncio.run(exercise())


def test_native_workspace_picker_is_not_a_python_http_product(tmp_path):
    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()), static_root=tmp_path,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(headers={"X-Pulsara-Connection-Id": "connection-1", "X-Pulsara-Connection-Generation": "1"}) as client:
                async with client.post(f"{server.origin}/api/workspace-directory/pick", json={}) as response:
                    assert response.status == 404
        finally:
            await server.aclose()
    asyncio.run(exercise())


async def _unexpected_reset(_postgres):
    raise AssertionError("unexpected database reset")


def _model_server_dependencies() -> dict[str, object]:
    runtime = test_model_runtime()

    async def refresh_database_state() -> None:
        return None

    return {
        "settings": runtime.settings,
        "catalog": runtime.catalog,
        "model_runtime": runtime,
        "database_state": lambda: "ready",
        "refresh_database_state": refresh_database_state,
        "reset_postgres": _unexpected_reset,
    }


class _Sessions:
    async def preview_plugin_import(self, *, source_path):
        assert source_path == "/plugin-source"
        return {"candidates": []}

    def __init__(self) -> None:
        self.core = SimpleNamespace(notify_scheduled_tasks_changed=AsyncMock())
        self.create_model_bindings: list[object] = []
        self.create_model_error: Exception | None = None
        self.reconnect_calls: list[tuple[str, str]] = []
        self.install_calls: list[tuple[str, str]] = []
        self.project_skill_toggle_calls: list[tuple[str, str, bool]] = []
        self.project_mcp_create_calls: list[tuple[str, str]] = []
        self.project_mcp_toggle_calls: list[tuple[str, str, str, bool]] = []
        self.project_mcp_remove_calls: list[tuple[str, str, str]] = []
        self.project_mcp_toggle_error: Exception | None = None
        self.user_mcp_toggle_calls: list[tuple[str, bool, str | None]] = []
        self.user_skill_toggle_calls: list[tuple[str, bool, str | None]] = []

    def bootstrap_payload(self) -> dict[str, object]:
        return {"application": {"name": "Pulsara", "version": "test"}}

    async def list_sessions(self) -> list[dict[str, object]]:
        return [
            {
                "id": "session:bwpogagzox7onyn52iumyctnkq",
                "title": "Bare loopback session",
                "status": "ready",
            }
        ]

    async def read_open_session_summary(self, session_id: str) -> dict[str, object]:
        assert session_id == "session:bwpogagzox7onyn52iumyctnkq"
        return {"id": session_id, "title": "Bare loopback session", "status": "ready"}

    async def create_session(
        self,
        *,
        workspace_kind: str,
        workspace_path: str | None,
        model_call_binding=None,
    ) -> SimpleNamespace:
        assert workspace_kind == "quick"
        assert workspace_path is None
        self.create_model_bindings.append(model_call_binding)
        if self.create_model_error is not None:
            raise self.create_model_error
        return SimpleNamespace(session_id='session:bwpogagzox7onyn52iumyctnkq')

    async def inspect_session_capabilities(self, session_id: str) -> dict[str, object]:
        return _capabilities(session_id)

    async def reconnect_session_mcp(
        self, session_id: str, server_id: str
    ) -> dict[str, object]:
        self.reconnect_calls.append((session_id, server_id))
        return _capabilities(session_id)

    async def install_session_skill(
        self,
        session_id: str,
        *,
        source_path: str,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, object]:
        self.install_calls.append((session_id, source_path))
        return {
            "installation": {
                "status": "INSTALLED",
                "installed": True,
                "message": "技能已经安装。",
            },
            "capabilities": _capabilities(session_id),
        }

    async def set_session_skill_enabled(
        self, session_id: str, *, skill_id: str, enabled: bool
    ) -> dict[str, object]:
        self.project_skill_toggle_calls.append((session_id, skill_id, enabled))
        return {
            "operation": {"status": "DISABLED", "success": True},
            "capabilities": _capabilities(session_id),
        }

    async def create_session_mcp_server(
        self, session_id: str, *, server_id: str, **_values: object
    ) -> dict[str, object]:
        self.project_mcp_create_calls.append((session_id, server_id))
        return {
            "operation": {"status": "ADDED", "success": True},
            "capabilities": _capabilities(session_id),
        }

    async def set_session_mcp_enabled(
        self,
        session_id: str,
        *,
        server_id: str,
        enabled: bool,
        expected_config_identity: str,
    ) -> dict[str, object]:
        if self.project_mcp_toggle_error is not None:
            raise self.project_mcp_toggle_error
        self.project_mcp_toggle_calls.append(
            (session_id, server_id, expected_config_identity, enabled)
        )
        return {
            "operation": {"status": "DISABLED", "success": True},
            "capabilities": _capabilities(session_id),
        }

    async def remove_session_mcp_server(
        self,
        session_id: str,
        *,
        server_id: str,
        expected_config_identity: str,
    ) -> dict[str, object]:
        self.project_mcp_remove_calls.append(
            (session_id, server_id, expected_config_identity)
        )
        return {
            "operation": {"status": "REMOVED", "success": True},
            "capabilities": _capabilities(session_id),
        }

    async def inspect_user_capabilities(self) -> dict[str, object]:
        return _user_capabilities()

    async def update_user_mcp_server(
        self,
        *,
        server_id: str,
        config: dict[str, object],
        expected: str,
        secret_changes: tuple,
        retain_credentials_confirmed: bool = False,
    ) -> dict[str, object]:
        assert expected == "current-docs"
        assert secret_changes == ()
        self.user_mcp_toggle_calls.append(
            (server_id, config["enabled"])
        )
        return {
            "operation": {"status": "DISABLED", "success": True},
            "capabilities": _user_capabilities(),
        }

    async def set_user_skill_enabled(
        self,
        *,
        skill_path: str,
        enabled: bool,
    ) -> dict[str, object]:
        self.user_skill_toggle_calls.append((skill_path, enabled))
        return {
            "operation": {"status": "DISABLED", "success": True},
            "capabilities": _user_capabilities(),
        }


def _capabilities(session_id: str) -> dict[str, object]:
    return {
        "session_id": session_id,
        "workspace_path": "/tmp/project",
        "skills": {
            "status": "ready",
            "items": [],
            "issues": [],
            "details": [],
            "roots": [],
        },
        "mcp": {
            "servers": [{"id": "docs", "name": "Docs", "status": "READY"}],
            "collisions": [],
        },
    }


def _user_capabilities() -> dict[str, object]:
    return {
        "roots": [
            {"kind": "agents", "path": "/Users/test/.agents"},
            {"kind": "pulsara", "path": "/Users/test/.pulsara"},
        ],
        "skills": {
            "status": "ready",
            "config_path": "/Users/test/.pulsara/skills.yaml",
            "items": [],
            "issues": [],
            "details": [],
            "roots": [],
        },
        "mcp": {
            "config_path": "/Users/test/.pulsara/mcp.yaml",
            "servers": [{"id": "docs", "name": "Docs", "enabled": True}],
        },
        "plugins": {"status": "ready", "items": [], "details": []},
    }


class _Bridge:
    def __init__(self) -> None:
        self.connect_calls: list[tuple[str, str, bool]] = []
        self.operation_calls: list[tuple[str, str, dict[str, object]]] = []

    async def require_chat_controller(
        self, connection_id, generation, *, session_id=None, require_directory=True
    ):
        assert connection_id == "connection-1" and generation == 1

    async def _connection(self, connection_id):
        return SimpleNamespace(connection_id=connection_id, generation=1)

    @asynccontextmanager
    async def open_connection(
        self,
        session_id: str,
        *,
        browser_instance_id: str,
        takeover: bool = False,
        reopen_tab: bool = True,
    ):
        self.connect_calls.append((session_id, browser_instance_id, takeover))
        yield {
            "connection_id": "connection-1",
            "connection_generation": 1,
            "session_id": session_id,
            "role": "controller",
        }

    async def command(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        self.operation_calls.append(("command", connection_id, body))
        return {"command_outcome": {"status": "PENDING"}}

    async def query_command(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        self.operation_calls.append(("query-command", connection_id, body))
        return {"query_command": {"control_query_status": "CONTROL_QUERY_FOUND"}}

    async def list_background_processes(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        self.operation_calls.append(("list-background-processes", connection_id, body))
        return {"background_processes": {"processes": []}}

    async def read_background_process_log(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        self.operation_calls.append(
            ("read-background-process-log", connection_id, body)
        )
        return {"background_process_log": {"output": "exact output"}}


@pytest.mark.parametrize("read_only", [True, False])
def test_subagent_capacity_preserves_body_after_admission_read(
    tmp_path: Path,
    monkeypatch,
    read_only: bool,
) -> None:
    async def exercise() -> None:
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        bridge = _Bridge()
        body = {
            "expected_session_id": 'session:h5s55h6wdwcq7jfbvl3txv32ge',
            "expected_host_session_id": 'host:wwcxgflwxmmjovez6gxjhmeqmi',
            "read_only": read_only,
            "target": 0 if read_only else 4,
        }
        capacity = {"subagent_capacity": {"target": 4, "occupied": 0}}

        async def read_capacity(connection_id, received):
            if "target" not in received:
                raise ValueError("missing capacity target")
            return capacity

        operation = AsyncMock(side_effect=read_capacity)
        admission = AsyncMock()
        monkeypatch.setattr(bridge, "subagent_capacity", operation, raising=False)
        monkeypatch.setattr(bridge, "require_chat_controller", admission)
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, bridge),
            static_root=tmp_path,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(cookie_jar=DummyCookieJar()) as client:
                async with client.post(
                    f"{server.origin}/api/connections/connection-1/subagent-capacity",
                    json=body,
                    headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
                ) as response:
                    assert response.status == 200, await response.text()
                    assert await response.json() == capacity
            operation.assert_awaited_once_with("connection-1", body)
            if read_only:
                admission.assert_not_awaited()
            else:
                admission.assert_awaited_once_with("connection-1", 1)
        finally:
            await server.aclose()

    asyncio.run(exercise())


def test_u2_http_prompt_body_enforces_actual_eight_mib_transport_boundary(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_http_prompt_body_boundary(tmp_path))


async def _exercise_http_prompt_body_boundary(tmp_path: Path) -> None:
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("Pulsara", encoding="utf-8")
    bridge = _Bridge()
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, bridge),
        static_root=static_root,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        database_state=lambda: "ready",
        **{
            key: value
            for key, value in _model_server_dependencies().items()
            if key != "database_state"
        },
    )
    await server.start()
    image_bytes = b'\x00\xff\\"' * 1_000_000
    encoded_image = base64.b64encode(image_bytes).decode("ascii")
    command = {
        "command_id": 'command:wfcgaonmaocj4datyiymt4jab4',
        "command_kind": "SUBMIT_PROMPT",
        "client_submission_id": 'command:wfcgaonmaocj4datyiymt4jab4',
        "requested_permission_mode": "PERMISSION_MODE_READ_ONLY",
        "prompt_content": {
            "parts": [
                {"type": "text", "text": 'escaping \\" 中文\n'},
                {
                    "type": "image",
                    "content_base64": encoded_image,
                    "declared_media_type": "image/png",
                },
            ]
        },
    }
    base = json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    maximum_http_bytes = 8 << 20
    assert len(base) < maximum_http_bytes
    exact = base + b" " * (maximum_http_bytes - len(base))
    headers = {
        "Content-Type": "application/json",
        "Origin": server.origin,
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.post(
                f"{server.origin}/api/connections/connection-1/command",
                data=exact,
                headers=headers,
            ) as response:
                assert response.status == 200
                assert (await response.json())["command_outcome"]["status"] == (
                    "PENDING"
                )
            [(operation, connection_id, received)] = bridge.operation_calls
            assert operation == "command"
            assert connection_id == "connection-1"
            received_parts = received["prompt_content"]["parts"]
            assert received_parts[0]["text"] == 'escaping \\" 中文\n'
            assert base64.b64decode(received_parts[1]["content_base64"]) == image_bytes

            async with client.post(
                f"{server.origin}/api/connections/connection-1/command",
                data=exact + b" ",
                headers=headers,
            ) as response:
                assert response.status == 413
            assert len(bridge.operation_calls) == 1
    finally:
        await server.aclose()


def test_zero_config_settings_and_database_surface_stays_usable(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_zero_config_settings_and_database(tmp_path))


async def _exercise_zero_config_settings_and_database(tmp_path: Path) -> None:
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("Pulsara settings", encoding="utf-8")
    base = test_model_runtime(
        input_modalities=("text", "image", "audio"),
        output_modalities=("text",),
    )
    settings = LocalSettingsStore(tmp_path / "pulsara" / "local-settings.yaml")
    runtime = ModelRuntime(
        settings=settings,
        catalog=base.catalog,
        route_wires=base.route_wires,
    )
    database_state = "database_not_configured"
    state_refreshes = 0

    async def refresh_database_state() -> None:
        nonlocal state_refreshes
        state_refreshes += 1

    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, _Bridge()),
        static_root=static_root,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        settings=settings,
        catalog=base.catalog,
        model_runtime=runtime,
        database_state=lambda: database_state,
        refresh_database_state=refresh_database_state,
        reset_postgres=_unexpected_reset,
    )
    await server.start()
    mutation_headers = {
        "Origin": server.origin,
        "Sec-Fetch-Site": "same-origin",
    }
    secret = "model-api-key-sentinel"
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.get(f"{server.origin}/api/app/bootstrap") as response:
                assert response.status == 200
                payload = await response.json()
                assert payload["database_state"] == "database_not_configured"
                assert payload["model_configurations"] == []

            async with client.get(f"{server.origin}/api/sessions") as response:
                assert response.status == 503
                assert (await response.json())["error"]["code"] == (
                    "DATABASE_DATA_PLANE_UNAVAILABLE"
                )

            async with client.get(f"{server.origin}/api/model-catalog") as response:
                assert response.status == 200
                catalog = await response.json()
                assert catalog["status"] == "ready"
                assert catalog["routes"][0]["route_id"] == "test"
                model = catalog["routes"][0]["models"][0]
                assert model["model_id"] == "test-model"
                assert model["input_modalities"] == ["text", "image", "audio"]
                assert model["output_modalities"] == ["text"]
                executable = [item for item in model["wire_apis"] if item["executable"]]
                assert [item["wire_api"] for item in executable] == ["openai_responses"]
                assert executable[0]["reasoning_wire_profiles"] == [
                    "provider_default",
                    "catalog_standard",
                ]

            async with client.post(
                f"{server.origin}/api/model-configurations",
                json={
                    "source": "models_dev",
                    "context_window_tokens": None,
                    "route_id": "test",
                    "model_id": "test-model",
                    "wire_api": "openai_responses",
                    "reasoning_wire_profile": "catalog_standard",
                    "api_key": secret,
                },
                headers=mutation_headers,
            ) as response:
                assert response.status == 201, await response.text()
                payload = await response.json()
                rendered = str(payload)
                assert secret not in rendered
                assert payload["model_configuration"]["credential_configured"] is True
                assert payload["model_configuration"]["input_modalities"] == [
                    "text",
                    "image",
                    "audio",
                ]
                assert payload["model_configuration"]["output_modalities"] == ["text"]
                connection_id = payload["model_configuration"]["id"]

            stored = settings.read()
            assert len(stored.model_connections) == 1
            assert stored.model_connections[0].id.value == connection_id
            assert stored.model_api_key(stored.model_connections[0].id) == secret
            assert secret in settings.path.read_text(encoding="utf-8")

            async with client.post(
                f"{server.origin}/api/model-configurations",
                json={
                    "source": "user_declared",
                    "configuration_name": "Local No Auth",
                    "input_modalities": ["text", "image"],
                    "base_url": "http://127.0.0.1:11434/v1",
                    "model_id": "local-model",
                    "wire_api": "openai_responses",
                    "authentication": "none",
                    "api_key": None,
                    "context_tokens": 256_000,
                    "max_output_tokens": 8_192,
                    "tool_call": True,
                    "reasoning": {"kind": "provider_default"},
                },
                headers=mutation_headers,
            ) as response:
                assert response.status == 201, await response.text()
                custom = (await response.json())["model_configuration"]
                assert custom["source"] == "user_declared"
                assert custom["route_name"] == "Local No Auth"
                assert custom["credential_configured"] is False
                assert custom["authentication"] == "none"
                assert custom["input_modalities"] == ["text", "image"]
                assert custom["reasoning_wire_profile"] == "provider_default"

            stored = settings.read()
            assert len(stored.model_connections) == 2
            assert stored.model_connections[1].user_declared is not None
            assert stored.model_connections[1].user_declared.input_modalities == (
                "text",
                "image",
            )

            async with client.delete(
                f"{server.origin}/api/model-configurations/{connection_id}",
                headers=mutation_headers,
            ) as response:
                assert response.status == 200
                deleted = await response.json()
                assert deleted["model_configuration_id"] == connection_id
                assert deleted["deleted"] is True
                assert [item["id"] for item in deleted["model_configurations"]] == [
                    custom["id"]
                ]
            stored = settings.read()
            assert [item.id.value for item in stored.model_connections] == [
                custom["id"]
            ]
            assert stored.model_api_keys == ()
            assert secret not in settings.path.read_text(encoding="utf-8")

            async with client.delete(
                f"{server.origin}/api/model-configurations/{connection_id}",
                headers=mutation_headers,
            ) as response:
                assert response.status == 200
                assert (await response.json())["deleted"] is False

            for kind in ("embedding", "rerank"):
                async with client.put(
                    f"{server.origin}/api/local-settings/memory-retrieval/{kind}",
                    json=input_for(kind, f"{kind}-secret"),
                    headers=mutation_headers,
                ) as response:
                    assert response.status == 200
                    assert (await response.json())[kind][
                        "credential_configured"
                    ] is True
                assert (
                    getattr(settings.read().memory_retrieval, kind).api_key
                    == f"{kind}-secret"
                )

            async with client.delete(
                f"{server.origin}/api/local-settings/memory-retrieval/embedding",
                headers=mutation_headers,
            ) as response:
                assert response.status == 200
                assert (await response.json())["embedding"] is None
            assert settings.read().memory_retrieval.embedding is None
            assert settings.read().memory_retrieval.rerank.api_key == "rerank-secret"

            async with client.put(
                f"{server.origin}/api/local-settings/postgres",
                json={
                    "runtime_dsn": "postgresql://pulsara@localhost:5432/pulsara",
                    "admin_dsn": None,
                },
                headers=mutation_headers,
            ) as response:
                assert response.status == 404
            assert state_refreshes == 0
            assert settings.read().postgres is None
            async with client.get(f"{server.origin}/api/local-settings") as response:
                assert "postgres" not in (await response.json())["local_settings"]
    finally:
        await server.aclose()


def test_model_configuration_edit_round_trip_and_draft_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_exercise_model_configuration_edit(tmp_path, monkeypatch))


async def _exercise_model_configuration_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "index.html").write_text("Pulsara settings", encoding="utf-8")
    from pulsara_agent.llm.model_catalog import (
        ReasoningEffortChoices,
        ReasoningSelectableControls,
    )
    from pulsara_agent.llm.model_connections import ModelConnectionId
    from pulsara_agent.llm.route_wires import production_route_wire_registry

    base = test_model_runtime(
        reasoning=ReasoningSelectableControls(
            effort=ReasoningEffortChoices(("low", "high"))
        )
    )
    store = LocalSettingsStore(tmp_path / "settings" / "local-settings.yaml")
    runtime = ModelRuntime(store, base.catalog, production_route_wire_registry())
    probes: list[dict[str, object]] = []

    async def probe(**kwargs: object) -> None:
        probes.append(kwargs)

    monkeypatch.setattr(http_server_module, "probe_model_connection", probe)
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, _Bridge()),
        static_root=tmp_path,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        **_model_server_dependencies_for_runtime(runtime),
    )
    await server.start()
    headers = {"Origin": server.origin, "Sec-Fetch-Site": "same-origin"}
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            for source in ("models_dev", "user_declared"):
                if source == "models_dev":
                    draft = {
                        "source": source,
                        "context_window_tokens": None,
                        "route_id": "test",
                        "model_id": "test-model",
                        "wire_api": "openai_chat_completions",
                        "reasoning_wire_profile": "catalog_standard",
                        "api_key": "edit-secret",
                    }
                else:
                    draft = {
                        "source": source,
                        "configuration_name": "Private",
                        "streaming": False,
                        "base_url": "https://private.example/v1",
                        "model_id": "private-model",
                        "wire_api": "openai_chat_completions",
                        "authentication": "bearer_api_key",
                        "api_key": "edit-secret",
                        "context_tokens": 300_000,
                        "max_output_tokens": 16_384,
                        "tool_call": False,
                        "input_modalities": None,
                        "reasoning": {
                            "kind": "thinking_effort",
                            "values": ["none", "high"],
                        },
                    }
                async with client.post(
                    f"{server.origin}/api/model-configurations",
                    json=draft,
                    headers=headers,
                ) as response:
                    assert response.status == 201, await response.text()
                    connection_id = (await response.json())["model_configuration"]["id"]
                url = f"{server.origin}/api/model-configurations/{connection_id}"
                before = store.read()
                async with client.get(url) as response:
                    assert response.status == 200
                    detail = await response.json()
                    assert "edit-secret" not in str(detail)
                    assert detail["configuration"] == {**draft, "api_key": None}
                    assert detail["credential_configured"] is True
                    edited = detail["configuration"]
                if source == "models_dev":
                    edited["reasoning_wire_profile"] = "effort"
                    edited["context_window_tokens"] = 256_000
                else:
                    edited["configuration_name"] = "Renamed Private"
                    edited["reasoning"] = {
                        "kind": "broad_compat",
                        "values": ["none", "high"],
                    }
                async with client.post(
                    f"{url}/test", json=edited, headers=headers
                ) as response:
                    assert response.status == 200
                assert store.read() == before
                assert probes[-1]["api_key"] == "edit-secret"
                assert probes[-1]["resolved"].config.id.value == connection_id
                async with client.put(url, json=edited, headers=headers) as response:
                    assert response.status == 200
                    summary = (await response.json())["model_configuration"]
                    assert summary["id"] == connection_id
                    assert summary["reasoning_wire_profile"] == (
                        "effort" if source == "models_dev" else "broad_compat"
                    )
                    assert "edit-secret" not in str(summary)
                    if source == "models_dev":
                        assert summary["context_window_tokens"] == 256_000
                        assert summary["max_output_tokens"] == 8_192
                assert (
                    store.read().model_api_key(ModelConnectionId(connection_id))
                    == "edit-secret"
                )
                async with client.get(url) as response:
                    assert (await response.json())["configuration"] == edited
                # The same draft cannot borrow credentials via the new-connection path.
                for suffix in ("", "/test"):
                    async with client.post(
                        f"{server.origin}/api/model-configurations{suffix}",
                        json=edited,
                        headers=headers,
                    ) as response:
                        assert response.status == 400
                before_invalid = store.read()
                if source == "models_dev":
                    for amount in (True, 255_999, 256_000.5, 256_001):
                        async with client.put(
                            url,
                            json={**edited, "context_window_tokens": amount},
                            headers=headers,
                        ) as response:
                            assert response.status == 400
                    async with client.put(
                        url,
                        json={**edited, "max_output_tokens": 16_384},
                        headers=headers,
                    ) as response:
                        assert response.status == 400
                    assert store.read() == before_invalid
                invalid = {**edited, "wire_api": "openai_responses"}
                if source == "models_dev":
                    invalid["reasoning_wire_profile"] = "thinking_effort"
                for method, suffix in ((client.put, ""), (client.post, "/test")):
                    async with method(
                        f"{url}{suffix}", json=invalid, headers=headers
                    ) as response:
                        assert response.status == 400
                assert store.read() == before_invalid
                if source == "user_declared":
                    changed_endpoint = {
                        **edited,
                        "base_url": "https://different.example/v1",
                    }
                    for method, suffix in ((client.put, ""), (client.post, "/test")):
                        async with method(
                            f"{url}{suffix}", json=changed_endpoint, headers=headers
                        ) as response:
                            assert response.status == 400
                            assert (await response.json())["error"][
                                "code"
                            ] == "MODEL_CONFIGURATION_EDIT_INVALID"
                    assert store.read() == before_invalid
                    assert len(probes) == 2
                    # Rotating an address requires an explicit new credential.
                    async with client.put(
                        url,
                        json={**changed_endpoint, "api_key": "new-endpoint-secret"},
                        headers=headers,
                    ) as response:
                        assert response.status == 200
                    assert (
                        store.read().model_api_key(ModelConnectionId(connection_id))
                        == "new-endpoint-secret"
                    )
                    no_auth = {**changed_endpoint, "authentication": "none"}
                    async with client.put(
                        url, json=no_auth, headers=headers
                    ) as response:
                        assert response.status == 200
                    assert (
                        store.read().model_api_key(ModelConnectionId(connection_id))
                        is None
                    )
                    # Invalid/unresolvable saved declarations still have a readable editor.
                    from dataclasses import replace

                    saved = store.read().connection(ModelConnectionId(connection_id))
                    await store.update_model_connection(
                        connection=replace(
                            saved,
                            target=replace(
                                saved.target,
                                wire_api=http_server_module.WireApi.OPENAI_RESPONSES,
                            ),
                        ),
                        api_key=None,
                    )
                    async with client.get(url) as response:
                        assert response.status == 200
                        assert (await response.json())["configuration"][
                            "reasoning"
                        ] == edited["reasoning"]
                async with client.delete(url, headers=headers) as response:
                    assert response.status == 200
                async with client.put(url, json=edited, headers=headers) as response:
                    assert response.status == 404
                async with client.get(url) as response:
                    assert response.status == 404
                assert store.read().model_connections == ()
    finally:
        await server.aclose()


def test_model_connection_test_is_independent_from_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_exercise_model_connection_test(tmp_path, monkeypatch))


async def _exercise_model_connection_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("Pulsara settings", encoding="utf-8")
    base = test_model_runtime()
    settings = LocalSettingsStore(tmp_path / "pulsara" / "local-settings.yaml")
    runtime = ModelRuntime(
        settings=settings,
        catalog=base.catalog,
        route_wires=base.route_wires,
    )
    observed: dict[str, object] = {}

    async def probe(**kwargs: object) -> None:
        observed.update(kwargs)

    monkeypatch.setattr(http_server_module, "probe_model_connection", probe)
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, _Bridge()),
        static_root=static_root,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        **_model_server_dependencies_for_runtime(runtime),
    )
    await server.start()
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.post(
                f"{server.origin}/api/model-configurations/test",
                json={
                    "source": "user_declared",
                    "configuration_name": "Private Gateway",
                    "input_modalities": ["text"],
                    "base_url": "https://models.example.test/v1",
                    "model_id": "private-model",
                    "wire_api": "openai_responses",
                    "authentication": "bearer_api_key",
                    "api_key": "transient-secret",
                    "context_tokens": 300_000,
                    "max_output_tokens": 16_384,
                    "tool_call": False,
                    "reasoning": {"kind": "effort", "values": ["low", "high"]},
                },
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert await response.json() == {"status": "ready"}
        assert settings.read().model_connections == ()
        assert settings.read().model_api_keys == ()
        resolved = observed["resolved"]
        assert resolved.config.user_declared.configuration_name == "Private Gateway"
        assert resolved.config.user_declared.input_modalities == ("text",)
        assert resolved.config.reasoning_wire_profile.value == "effort"
        assert observed["api_key"] == "transient-secret"
    finally:
        await server.aclose()


def test_settings_catalog_refresh_reports_invalid_without_losing_snapshot(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_settings_catalog_refresh_failure(tmp_path))


async def _exercise_settings_catalog_refresh_failure(tmp_path: Path) -> None:
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("Pulsara settings", encoding="utf-8")
    runtime = test_model_runtime()

    async def invalid_fetch() -> object:
        raise ValueError("invalid json")

    runtime.catalog.client = ModelsDevCatalogClient(fetch_override=invalid_fetch)
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, _Bridge()),
        static_root=static_root,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        **_model_server_dependencies_for_runtime(runtime),
    )
    await server.start()
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.post(
                f"{server.origin}/api/model-catalog/refresh",
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 502
                assert (await response.json())["error"]["code"] == (
                    "model_catalog_invalid"
                )
            async with client.get(f"{server.origin}/api/model-catalog") as response:
                assert response.status == 200
                assert (await response.json())["status"] == "ready"
    finally:
        await server.aclose()


def _model_server_dependencies_for_runtime(runtime: ModelRuntime) -> dict[str, object]:
    async def refresh_database_state() -> None:
        return None

    return {
        "settings": runtime.settings,
        "catalog": runtime.catalog,
        "model_runtime": runtime,
        "database_state": lambda: "ready",
        "refresh_database_state": refresh_database_state,
        "reset_postgres": _unexpected_reset,
    }


def test_public_woff2_uses_font_mime_and_original_file_transfer(tmp_path: Path) -> None:
    async def exercise():
        static = tmp_path / "static"
        assets = static / "assets"
        assets.mkdir(parents=True)
        (static / "index.html").write_text("Pulsara", encoding="utf-8")
        payload = b"wOF2 transport fixture"
        (assets / "ui.woff2").write_bytes(payload)
        outside = tmp_path / "outside.woff2"
        outside.write_bytes(b"outside static root")
        (assets / "escape.woff2").symlink_to(outside)
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()), static_root=static,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(cookie_jar=DummyCookieJar()) as client:
                async with client.get(f"{server.origin}/assets/ui.woff2") as response:
                    assert response.status == 200
                    assert response.headers["Content-Type"] == "font/woff2"
                    assert await response.read() == payload
                async with client.get(
                    f"{server.origin}/assets/ui.woff2", headers={"Range": "bytes=0-3"}
                ) as response:
                    assert response.status == 206
                    assert response.headers["Content-Type"] == "font/woff2"
                    assert await response.read() == b"wOF2"
                async with client.get(f"{server.origin}/assets/escape.woff2") as response:
                    assert response.status == 404
        finally:
            await server.aclose()
    asyncio.run(exercise())


def test_bare_loopback_origin_serves_app_and_api_without_authentication(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_bare_loopback_origin(tmp_path))


async def _exercise_bare_loopback_origin(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        "<!doctype html><title>Pulsara</title><main>local workbench</main>",
        encoding="utf-8",
    )
    bridge = _Bridge()
    sessions = _Sessions()
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, sessions),
        bridge=cast(RendererBridge, bridge),
        static_root=tmp_path,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        **_model_server_dependencies(),
    )
    await server.start()
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.get(
                f"{server.origin}/", allow_redirects=False
            ) as response:
                assert response.status == 200
                assert response.content_type == "text/html"
                assert await response.read() == (tmp_path / "index.html").read_bytes()
                assert response.headers.get("Location") is None
                assert "Set-Cookie" not in response.headers

            async with client.get(f"{server.origin}/api/app/bootstrap") as response:
                assert response.status == 200
                payload = await response.json()
                assert payload["runtime"]["origin"] == server.origin

            async with client.post(
                f"{server.origin}/api/capabilities/plugins/preview-import",
                json={"source_path": "/plugin-source"},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert await response.json() == {"candidates": []}
            async with client.post(
                f"{server.origin}/api/capabilities/plugins/preview-import",
                json={"source_path": "/plugin-source", "source_format": "claude"},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 400

            async with client.get(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities"
            ) as response:
                assert response.status == 200
                assert (await response.json())["mcp"]["servers"][0]["id"] == "docs"

            async with client.get(
                f"{server.origin}/api/capabilities",
            ) as response:
                assert response.status == 200
                payload = await response.json()
                assert [item["kind"] for item in payload["roots"]] == [
                    "agents",
                    "pulsara",
                ]

            async with client.post(
                f"{server.origin}/api/capabilities/skills/enabled",
                json={
                    "path": "/Users/test/.agents/skills/review/SKILL.md",
                    "enabled": False,
                },
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 200
                assert sessions.user_skill_toggle_calls == [
                    (
                        "/Users/test/.agents/skills/review/SKILL.md",
                        False,
                    )
                ]

            async with client.put(
                f"{server.origin}/api/capabilities/mcp/docs",
                json={
                    "config": {"enabled": False},
                    "expected_identity": "current-docs",
                },
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 200
                assert sessions.user_mcp_toggle_calls == [("docs", False)]

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/mcp/docs/reconnect",
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 200
                assert sessions.reconnect_calls == [("session:bwpogagzox7onyn52iumyctnkq", "docs")]

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/skills/install",
                json={"source_path": "/tmp/pdf"},
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 200
                assert (await response.json())["installation"]["installed"] is True
                assert sessions.install_calls == [("session:bwpogagzox7onyn52iumyctnkq", "/tmp/pdf")]

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/skills/enabled",
                json={"skill_id": "pulsara:review", "enabled": False},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert sessions.project_skill_toggle_calls == [
                    ("session:bwpogagzox7onyn52iumyctnkq", "pulsara:review", False)
                ]

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/mcp",
                json={
                    "server_id": "project-docs",
                    "config": {
                        "display_name": "Project Docs",
                        "transport": {
                            "type": "streamable_http",
                            "endpoint": "https://example.com/mcp",
                        },
                        "scope_policy": "ROOT_AND_SUBAGENTS",
                    },
                },
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 201, await response.text()
                assert sessions.project_mcp_create_calls == [
                    ("session:bwpogagzox7onyn52iumyctnkq", "project-docs")
                ]

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/mcp/project-docs/enabled",
                json={"enabled": False, "config_identity": "config-v1"},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert sessions.project_mcp_toggle_calls == [
                    ("session:bwpogagzox7onyn52iumyctnkq", "project-docs", "config-v1", False)
                ]

            sessions.project_mcp_toggle_error = McpManagementConflict("changed")
            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/mcp/project-docs/enabled",
                json={"enabled": True, "config_identity": "config-v1"},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 409
                payload = await response.json()
                assert payload["error"]["code"] == "PROJECT_CAPABILITY_STALE"
                assert payload["error"]["retryable"] is True
            sessions.project_mcp_toggle_error = None

            async with client.delete(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/capabilities/mcp/project-docs",
                json={"config_identity": "config-v1"},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert sessions.project_mcp_remove_calls == [
                    ("session:bwpogagzox7onyn52iumyctnkq", "project-docs", "config-v1")
                ]

            async with client.post(
                f"{server.origin}/api/sessions",
                json={"workspace_kind": "quick"},
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 201, await response.text()
                assert (await response.json())["session"]["id"] == "session:bwpogagzox7onyn52iumyctnkq"

            initial_binding = {
                "connection_id": "connection:7dy6gjvd3p64ynsewun5vkwc2e",
                "reasoning": {"kind": "effort", "value": "high"},
            }
            async with client.post(
                f"{server.origin}/api/sessions",
                json={"workspace_kind": "quick", "model_call_binding": initial_binding},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 201, await response.text()
            from pulsara_agent.llm.model_connections import model_call_binding_to_dict

            assert (
                model_call_binding_to_dict(sessions.create_model_bindings[-1])
                == initial_binding
            )
            create_count = len(sessions.create_model_bindings)
            for invalid_binding in (
                None,
                {"connection_id": "untyped-model"},
                {**initial_binding, "extra": True},
            ):
                async with client.post(
                    f"{server.origin}/api/sessions",
                    json={
                        "workspace_kind": "quick",
                        "model_call_binding": invalid_binding,
                    },
                    headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
                ) as response:
                    assert response.status == 400
                    assert (await response.json())["error"][
                        "code"
                    ] == "MODEL_BINDING_INVALID"
            assert len(sessions.create_model_bindings) == create_count

            sessions.create_model_error = (
                SessionControlRejected(
                    "MODEL_BINDING_INVALID", "model connection metadata is unavailable"
                )
            )
            async with client.post(
                f"{server.origin}/api/sessions",
                json={"workspace_kind": "quick", "model_call_binding": initial_binding},
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 400
                assert (await response.json())["error"][
                    "code"
                ] == "MODEL_BINDING_INVALID"
            sessions.create_model_error = None

            async with client.post(
                f"{server.origin}/api/sessions/session:bwpogagzox7onyn52iumyctnkq/connections",
                json={
                    "browser_instance_id": ("transport:bmfvi4e2s3vzud2yulgcsnpqr4"),
                    "takeover": True,
                },
                headers={
                    "Origin": server.origin,
                    "Sec-Fetch-Site": "same-origin",
                },
            ) as response:
                assert response.status == 201, await response.text()
                assert (await response.json())["role"] == "controller"
                assert bridge.connect_calls == [
                    (
                        "session:bwpogagzox7onyn52iumyctnkq",
                        "transport:bmfvi4e2s3vzud2yulgcsnpqr4",
                        True,
                    )
                ]

            control = {
                "command_id": (
                    'command:epo527lkblm6x3argyixvfuhtq'
                ),
                "command_kind": "TERMINATE_BACKGROUND_PROCESS",
                "expected_session_id": "session:bwpogagzox7onyn52iumyctnkq",
                "expected_host_session_id": 'host:ietg2wofhfxet4wnk5kpqmbsq4',
                "target_process_id": 'process:77t67dg5pb4j4dif5xd3xcidwe',
            }
            async with client.post(
                f"{server.origin}/api/connections/connection-1/command",
                json=control,
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert (await response.json())["command_outcome"]["status"] == (
                    "PENDING"
                )

            async with client.post(
                f"{server.origin}/api/connections/connection-1/list-background-processes",
                json={
                    "expected_session_id": "session:bwpogagzox7onyn52iumyctnkq",
                    "expected_host_session_id": 'host:ietg2wofhfxet4wnk5kpqmbsq4',
                    "maximum_items": 13,
                },
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200

            async with client.post(
                f"{server.origin}/api/connections/connection-1/read-background-process-log",
                json={
                    "expected_session_id": "session:bwpogagzox7onyn52iumyctnkq",
                    "expected_host_session_id": 'host:ietg2wofhfxet4wnk5kpqmbsq4',
                    "process_id": 'process:77t67dg5pb4j4dif5xd3xcidwe',
                    "output_cursor": "output:2",
                    "max_output_chars": 4096,
                },
                headers={"Origin": server.origin, "Sec-Fetch-Site": "same-origin"},
            ) as response:
                assert response.status == 200
                assert (await response.json())["background_process_log"][
                    "output"
                ] == "exact output"

            assert bridge.operation_calls == [
                ("command", "connection-1", control),
                (
                    "list-background-processes",
                    "connection-1",
                    {
                        "expected_session_id": "session:bwpogagzox7onyn52iumyctnkq",
                        "expected_host_session_id": 'host:ietg2wofhfxet4wnk5kpqmbsq4',
                        "maximum_items": 13,
                    },
                ),
                (
                    "read-background-process-log",
                    "connection-1",
                    {
                        "expected_session_id": "session:bwpogagzox7onyn52iumyctnkq",
                        "expected_host_session_id": 'host:ietg2wofhfxet4wnk5kpqmbsq4',
                        "process_id": 'process:77t67dg5pb4j4dif5xd3xcidwe',
                        "output_cursor": "output:2",
                        "max_output_chars": 4096,
                    },
                ),
            ]
    finally:
        await server.aclose()


def test_loopback_surface_keeps_host_and_cross_site_mutation_guards(
    tmp_path: Path,
) -> None:
    asyncio.run(_exercise_request_guards(tmp_path))


async def _exercise_request_guards(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
    server = LocalHttpServer(
        sessions=cast(LocalSessionController, _Sessions()),
        bridge=cast(RendererBridge, object()),
        static_root=tmp_path,
        requested_port=0,
        is_ready=lambda: True,
        is_draining=lambda: False,
        **_model_server_dependencies(),
    )
    await server.start()
    try:
        async with ClientSession(
            cookie_jar=DummyCookieJar(),
            headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            },
        ) as client:
            async with client.get(
                f"{server.origin}/api/app/bootstrap",
                headers={"Host": f"localhost:{server.port}"},
            ) as response:
                assert response.status == 421
                assert (await response.json())["error"]["code"] == "HOST_REJECTED"

            async with client.post(
                f"{server.origin}/api/sessions",
                json={"workspace_kind": "quick"},
                headers={"Origin": "https://example.invalid"},
            ) as response:
                assert response.status == 403
                assert (await response.json())["error"]["code"] == "ORIGIN_REJECTED"

            async with client.post(
                f"{server.origin}/api/sessions",
                json={"workspace_kind": "quick"},
                headers={"Sec-Fetch-Site": "cross-site"},
            ) as response:
                assert response.status == 403
                assert (await response.json())["error"][
                    "code"
                ] == "CROSS_SITE_REQUEST_REJECTED"
    finally:
        await server.aclose()


def test_user_skill_switch_is_an_atomic_path_based_user_config(tmp_path: Path) -> None:
    config_path = tmp_path / ".pulsara" / "skills.yaml"
    skill_path = tmp_path / ".agents" / "skills" / "review" / "SKILL.md"

    set_user_skill_enabled(
        skill_path=skill_path,
        enabled=False,
        config_path=config_path,
    )
    disabled = load_user_skill_config(config_path=config_path)
    assert disabled.available is True
    assert disabled.enabled_for(skill_path) is False

    set_user_skill_enabled(
        skill_path=skill_path,
        enabled=True,
        config_path=config_path,
    )
    enabled = load_user_skill_config(config_path=config_path)
    assert enabled.enabled_for(skill_path) is True

    config_path.write_text("skills: [broken", encoding="utf-8")
    unavailable = load_user_skill_config(config_path=config_path)
    assert unavailable.available is False
    assert unavailable.enabled_for(skill_path) is False


def test_user_mcp_live_overlay_requires_exact_user_source_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_path = tmp_path / "user-mcp.yaml"
    workspace = tmp_path / "workspace"
    workspace_config_path = workspace / ".pulsara" / "mcp.yaml"
    workspace_config_path.parent.mkdir(parents=True)
    user_path.write_text(
        "servers:\n"
        "  docs:\n"
        "    transport:\n"
        "      type: streamable_http\n"
        "      endpoint: https://user.example/mcp\n",
        encoding="utf-8",
    )
    workspace_config_path.write_text(
        "servers:\n"
        "  docs:\n"
        "    transport:\n"
        "      type: streamable_http\n"
        "      endpoint: https://workspace.example/mcp\n",
        encoding="utf-8",
    )
    (user_config,) = mcp_config.load_mcp_server_configs(user_config_path=user_path)
    (workspace_config,) = mcp_config.load_mcp_server_configs(
        workspace_root=workspace,
        user_config_path=user_path,
        trust_workspace_config=True,
    )

    live_server = SimpleNamespace(
        server_id="docs",
        status=SimpleNamespace(value="READY"),
        exposed_tool_count=1,
        resource_count=0,
        resource_template_count=0,
        prompt_count=0,
        sanitized_instructions="workspace instructions",
        stable_failure_category=None,
    )
    live_tool = SimpleNamespace(
        server_id="docs",
        provider_name="workspace_tool",
        remote_name="workspace_tool",
        description="workspace-only description",
        effect="READ_ONLY",
        available_to_subagents=False,
        parallel_safe=False,
    )

    monkeypatch.setattr(
        capability_projection_module,
        "_user_plugins_payload",
        lambda _inspection, _resolver: {"status": "ready", "items": [], "details": []},
    )

    def project(live_config: object) -> dict[str, object]:
        return session_controller_module._user_capability_payload(
            skills={},
            mcp_configs=(user_config,),
            plugins=object(),
            secret_resolver=lambda _binding: None,
            live_inspections=(SimpleNamespace(
                mcp_catalog=SimpleNamespace(servers=(live_server,)),
                mcp_configured_servers=(live_config,),
                mcp_tools=(live_tool,),
            ),),
        )

    workspace_payload = project(
        SimpleNamespace(
            server_id="docs",
            resolved_config_identity=workspace_config.resolved_config_identity,
            source_kind=mcp_config.McpLocalConfigSourceKind.WORKSPACE.value,
            status_matches_config=True,
        )
    )
    workspace_item = workspace_payload["mcp"]["servers"][0]  # type: ignore[index]
    assert workspace_item["status"] == "CONFIGURED"
    assert workspace_item["tool_count"] == 0
    assert workspace_item["tools"] == []

    joined_payload = project(
        SimpleNamespace(
            server_id="docs",
            resolved_config_identity=user_config.resolved_config_identity,
            source_kind=mcp_config.McpLocalConfigSourceKind.USER.value,
            status_matches_config=True,
        )
    )
    joined_item = joined_payload["mcp"]["servers"][0]  # type: ignore[index]
    assert joined_item["status"] == "READY"
    assert joined_item["tool_count"] == 1
    assert joined_item["tools"][0]["name"] == "workspace_tool"

    stale_user_path = tmp_path / "stale-user-mcp.yaml"
    stale_user_path.write_text(
        "servers:\n"
        "  docs:\n"
        "    transport:\n"
        "      type: streamable_http\n"
        "      endpoint: https://old-user.example/mcp\n",
        encoding="utf-8",
    )
    (stale_user_config,) = mcp_config.load_mcp_server_configs(
        user_config_path=stale_user_path
    )
    stale_payload = project(
        SimpleNamespace(
            server_id="docs",
            resolved_config_identity=stale_user_config.resolved_config_identity,
            source_kind=mcp_config.McpLocalConfigSourceKind.USER.value,
            status_matches_config=True,
        )
    )
    stale_item = stale_payload["mcp"]["servers"][0]  # type: ignore[index]
    assert stale_item["status"] == "CONFIGURED"
    assert stale_item["tool_count"] == 0
    assert stale_item["tools"] == []

    retained_status_payload = project(
        SimpleNamespace(
            server_id="docs",
            resolved_config_identity=user_config.resolved_config_identity,
            source_kind=mcp_config.McpLocalConfigSourceKind.USER.value,
            status_matches_config=False,
        )
    )
    retained_status_item = retained_status_payload["mcp"]["servers"][0]  # type: ignore[index]
    assert retained_status_item["status"] == "CONFIGURED"
    assert retained_status_item["tool_count"] == 0
    assert retained_status_item["tools"] == []


def test_workspace_path_candidates_http_contract_and_security(tmp_path):
    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        sessions = _Sessions()
        listing = {"directory": "/selected", "items": [], "next_cursor": None}
        sessions.complete_workspace_paths = AsyncMock(
            side_effect=[listing, OSError("unreadable"), KeyError("missing")]
        )
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, sessions),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=tmp_path,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(
                headers={
                    "X-Pulsara-Connection-Id": "connection-1",
                    "X-Pulsara-Connection-Generation": "1",
                }
            ) as client:
                url = f"{server.origin}/api/sessions/selected/path-candidates"
                for headers, status in [
                    ({"Origin": "https://other.test"}, 403),
                    ({"Sec-Fetch-Site": "cross-site"}, 403),
                    ({"Host": "other.test"}, 421),
                ]:
                    async with client.post(
                        url, json={"prefix": ""}, headers=headers
                    ) as response:
                        assert response.status == status
                sessions.complete_workspace_paths.assert_not_awaited()
                for body in [
                    {},
                    {"prefix": []},
                    {"prefix": "", "cursor": 123},
                    {"prefix": "", "root": "/override"},
                ]:
                    async with client.post(url, json=body) as response:
                        assert response.status == 400
                sessions.complete_workspace_paths.assert_not_awaited()
                async with client.post(
                    url,
                    json={"prefix": "文档 folder/", "cursor": "Report.pdf"},
                    headers={"Origin": server.origin},
                ) as response:
                    assert response.status == 200
                    assert await response.json() == listing
                sessions.complete_workspace_paths.assert_awaited_with(
                    "selected", "文档 folder/", "Report.pdf"
                )
                async with client.post(url, json={"prefix": "missing/"}) as response:
                    assert response.status == 400
                    assert (await response.json())["error"][
                        "code"
                    ] == "PATH_CANDIDATES_UNAVAILABLE"
                async with client.post(url, json={"prefix": ""}) as response:
                    assert response.status == 404
        finally:
            await server.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("custom_home", [False, True])
def test_settings_expose_effective_home_readonly_independently_of_cwd(
    tmp_path, monkeypatch, custom_home
):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "os-home"))
    home = (
        tmp_path / "custom-home" if custom_home else tmp_path / "os-home" / ".pulsara"
    )
    if custom_home:
        monkeypatch.setenv("PULSARA_HOME", str(home))
    else:
        monkeypatch.delenv("PULSARA_HOME", raising=False)
    launch = tmp_path / "launch"
    launch.mkdir()
    monkeypatch.chdir(launch)
    home.mkdir(parents=True)
    marker = home / "keep.txt"
    marker.write_text("unchanged")

    async def exercise():
        static = tmp_path / "static"
        static.mkdir()
        (static / "index.html").write_text("Pulsara")
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=static,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession(
                headers={
                    "X-Pulsara-Connection-Id": "connection-1",
                    "X-Pulsara-Connection-Generation": "1",
                }
            ) as client:
                for path in ("/api/app/bootstrap", "/api/local-settings"):
                    async with client.get(server.origin + path) as response:
                        assert response.status == 200
                        assert (await response.json())["local_settings"][
                            "pulsara_home"
                        ] == str(home)
        finally:
            await server.aclose()

    asyncio.run(exercise())
    assert marker.read_text() == "unchanged"
    assert sorted(item.name for item in home.iterdir()) == ["keep.txt"]


def test_memory_settings_http_errors_are_specific_and_confirmation_is_atomic(tmp_path):
    async def exercise():
        root = tmp_path / "static"
        root.mkdir()
        (root / "index.html").write_text("Pulsara")
        deps = _model_server_dependencies()
        store = LocalSettingsStore(tmp_path / "home" / "local-settings.yaml")
        deps["settings"] = store
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=root,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            **deps,
        )
        await server.start()
        try:
            async with ClientSession(
                headers={
                    "X-Pulsara-Connection-Id": "connection-1",
                    "X-Pulsara-Connection-Generation": "1",
                }
            ) as client:
                base = server.origin + "/api/local-settings/memory-retrieval"
                assert store.read().memory_retrieval.history_enabled is False
                before = store.read().memory_retrieval
                for enabled in (True, False):
                    async with client.put(
                        base + "/history-enabled", json={"enabled": enabled}
                    ) as response:
                        assert response.status == 200
                    assert store.read().memory_retrieval.history_enabled is enabled
                    assert store.read().memory_retrieval.embedding == before.embedding
                    assert (
                        store.read().memory_retrieval.ranking_mode
                        == before.ranking_mode
                    )
                for malformed in (
                    {"enabled": "yes"},
                    {"enabled": True, "extra": 1},
                    {},
                ):
                    async with client.put(
                        base + "/history-enabled", json=malformed
                    ) as response:
                        assert response.status == 400
                    assert store.read().memory_retrieval == before
                async with client.put(
                    base + "/ranking-mode", json={"mode": "decision"}
                ) as response:
                    assert response.status == 400
                    error = (await response.json())["error"]
                    assert error["code"] == "INVALID_MEMORY_MODEL"
                    assert error["retryable"] is False
                assert store.read().memory_retrieval == before
                payload = input_for("embedding", "fixture-secret")
                payload["connection"]["endpoint"] = "https://provider.example"
                async with client.post(
                    base + "/embedding/test", json=payload
                ) as response:
                    assert response.status == 400
                    error = (await response.json())["error"]
                    assert error["code"] == "INVALID_MEMORY_MODEL"
                    assert error["retryable"] is False
                    assert "fixture-secret" not in str(error)
                assert store.read().memory_retrieval == before
                payload = input_for("embedding", "fixture-secret", activate=True)
                payload.pop("confirm_reembed")
                async with client.put(base + "/embedding", json=payload) as response:
                    assert response.status == 409
                    assert (await response.json())["error"][
                        "code"
                    ] == "EMBEDDING_CONFIRMATION_REQUIRED"
                assert store.read().memory_retrieval.embedding is None
                assert store.read().memory_retrieval.embedding_enabled is False
        finally:
            await server.aclose()

    asyncio.run(exercise())


def _schedule_values():
    return {
        "name": "Daily report",
        "prompt": "Prepare a report.",
        "schedule": {"kind": "daily", "start_date": "2026-10-13", "time": "09:00"},
        "timezone": "Asia/Shanghai",
        "permission_mode": "read-only",
    }


def test_scheduled_http_filters_active_session_and_returns_activation_conflicts(
    tmp_path,
):
    from pulsara_agent.scheduling.contracts import ScheduledTaskError

    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        tasks = SimpleNamespace(
            list=AsyncMock(return_value={"tasks": [], "next_cursor": None}),
            list_sessions=AsyncMock(return_value={"sessions": [], "next_cursor": None}),
            create=AsyncMock(
                side_effect=ScheduledTaskError(
                    "ACTIVE_TASK_CONFLICT",
                    "此会话已有活跃的定时任务，请先暂停或取消该任务。",
                )
            ),
        )
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=tmp_path,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            scheduled_tasks=tasks,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession() as client:
                url = f"{server.origin}/api/scheduled-tasks"
                async with client.get(
                    url, params={"status": "ACTIVE", "session_id": 'session:qlp745d22i4ns5hrvdxtssrowu'}
                ) as response:
                    assert response.status == 200
                    assert await response.json() == {"tasks": [], "next_cursor": None}
                tasks.list.assert_awaited_once_with(
                    cursor=None, status="ACTIVE", session_id='session:qlp745d22i4ns5hrvdxtssrowu'
                )
                async with client.get(url + "/sessions", params={"query": "报告", "cursor": 'session:3vmecxqlkj5gxwetbhs6yz2f5e'}) as response:
                    assert response.status == 200
                    assert await response.json() == {"sessions": [], "next_cursor": None}
                tasks.list_sessions.assert_awaited_once_with(query="报告", cursor='session:3vmecxqlkj5gxwetbhs6yz2f5e')
                async with client.get(url + "/sessions", params={"status": "ACTIVE"}) as response:
                    assert response.status == 400
                async with client.get(url, params={"session_id": ""}) as response:
                    assert response.status == 400
                assert tasks.list.await_count == 1
                for invalid_values in ({}, {**_schedule_values(), "permission_mode": None},
                    {**_schedule_values(), "expected_revision": 1},
                    {**_schedule_values(), "schedule": {"kind":"interval", "seconds":60}}):
                    async with client.post(
                        url,
                        json={"session_id": 'session:qlp745d22i4ns5hrvdxtssrowu', "values": invalid_values, "status": "ACTIVE"},
                        headers={"Origin": server.origin},
                    ) as response:
                        assert response.status == 400
                        assert (await response.json())["error"]["code"] == "INVALID_REQUEST"
                tasks.create.assert_not_awaited()
                values = _schedule_values()
                async with client.post(
                    url,
                    json={"session_id": 'session:qlp745d22i4ns5hrvdxtssrowu', "values": values, "status": "ACTIVE"},
                    headers={"Origin": server.origin},
                ) as response:
                    assert response.status == 409
                    value = await response.json()
                    assert value["error"]["code"] == "ACTIVE_TASK_CONFLICT"
                    assert value["error"]["retryable"] is False
                tasks.create.assert_awaited_once_with(session_id='session:qlp745d22i4ns5hrvdxtssrowu', values=values, status="ACTIVE")
                tasks.create.side_effect = None
                tasks.create.return_value = {"status": "PAUSED", "next_run_at": None}
                for status_fields in ({}, {"status": None}, {"status": "PAUSED"}):
                    async with client.post(url, json={"session_id": 'session:qlp745d22i4ns5hrvdxtssrowu', "values": values, **status_fields}, headers={"Origin": server.origin}) as response:
                        assert response.status == 201, await response.text()
                    tasks.create.assert_awaited_with(session_id='session:qlp745d22i4ns5hrvdxtssrowu', values=values, **status_fields)
                accepted = tasks.create.await_count
                for invalid in ("", "active", False, 0, [], {}):
                    async with client.post(url, json={"session_id": 'session:qlp745d22i4ns5hrvdxtssrowu', "values": values, "status": invalid}, headers={"Origin": server.origin}) as response:
                        assert response.status == 400
                assert tasks.create.await_count == accepted
        finally:
            await server.aclose()

    asyncio.run(exercise())


def test_scheduled_http_uses_shared_run_once_and_exposes_atomic_switch(tmp_path):
    from pulsara_agent.identity import random_id

    async def exercise():
        task_id, target_id = random_id("schedule"), random_id("schedule")
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        tasks = SimpleNamespace(
            run_now=AsyncMock(
                return_value={
                    "queue_item_id": 'queue:go2sr4bw2g7jcnyhej4mv6lowy',
                    "delivery_mode": "NEW_TURN",
                    "target_turn_id": None,
                    "execution": {"status": "QUEUED"},
                }
            ),
            switch=AsyncMock(return_value={"paused": {}, "active": {}}),
        )
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()),
            static_root=tmp_path,
            requested_port=0,
            is_ready=lambda: True,
            is_draining=lambda: False,
            scheduled_tasks=tasks,
            **_model_server_dependencies(),
        )
        await server.start()
        try:
            async with ClientSession() as client:
                headers = {"Origin": server.origin}
                url = f"{server.origin}/api/scheduled-tasks/{task_id}"
                request = {
                    "task_id": task_id,
                    "session_id": 'session:l4p7t6tyfjlsv5msxuzr6iecxa',
                    "expected_revision": 1,
                    "client_command_id": 'command:ixcb4wvcqu377kfd6vpgk2sc3u',
                    "request_at_utc": "2026-10-13T00:00:00Z",
                }
                async with client.post(
                    url + "/run-now", json=request, headers=headers
                ) as response:
                    assert response.status == 200
                tasks.run_now.assert_awaited_once_with(request)
                async with client.post(
                    url + "/run-now",
                    json={**request, "trigger_source": "TIMER"},
                    headers=headers,
                ) as response:
                    assert response.status == 400
                assert tasks.run_now.await_count == 1
                target = {
                    "kind": "existing",
                    "target": {"kind": "SCHEDULE", "task_id": target_id},
                    "expected_revision": 2,
                }
                async with client.post(
                    url + "/switch",
                    json={"expected_revision": 1, "replacement": target},
                    headers=headers,
                ) as response:
                    assert response.status == 200
                tasks.switch.assert_awaited_once_with(
                    task_id=task_id, expected_revision=1, replacement=target
                )
                replacement = {"kind": "create", "values": _schedule_values()}
                async with client.post(
                    url + "/switch",
                    json={"expected_revision": 3, "replacement": replacement},
                    headers=headers,
                ) as response:
                    assert response.status == 200
                tasks.switch.assert_awaited_with(
                    task_id=task_id, expected_revision=3, replacement=replacement
                )
                async with client.post(
                    url + "/switch",
                    json={"expected_revision": 3, "target": replacement},
                    headers=headers,
                ) as response:
                    assert response.status == 400
                assert tasks.switch.await_count == 2
        finally:
            await server.aclose()

    asyncio.run(exercise())


def test_custom_model_discovery_is_user_level_and_never_saves_drafts(tmp_path, monkeypatch):
    async def exercise():
        (tmp_path / 'index.html').write_text('Pulsara', encoding='utf-8')
        base = test_model_runtime()
        settings = LocalSettingsStore(tmp_path / 'pulsara' / 'local-settings.yaml')
        runtime = ModelRuntime(settings=settings, catalog=base.catalog, route_wires=base.route_wires)
        discover = AsyncMock(return_value=['model-a', 'model-b'])
        monkeypatch.setattr(http_server_module, 'discover_model_ids', discover)
        dependencies = _model_server_dependencies_for_runtime(runtime)
        dependencies['database_state'] = lambda: 'database_not_configured'
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, _Sessions()),
            bridge=cast(RendererBridge, _Bridge()), static_root=tmp_path,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **dependencies,
        )
        await server.start()
        try:
            # No session/connection headers, no live host, no database.
            async with ClientSession(headers={'Origin': server.origin}) as client:
                endpoint = f'{server.origin}/api/model-configurations/discover'
                draft = {'base_url': 'https://custom.example/gateway/v1/', 'authentication': 'bearer_api_key', 'api_key': None, 'connection_id': None}
                async with client.post(endpoint, json=draft) as response:
                    assert response.status == 200
                    assert await response.json() == {'model_ids': ['model-a', 'model-b']}
                discover.assert_awaited_with(base_url='https://custom.example/gateway/v1', api_key=None)
                assert not settings.path.exists()

                async with client.post(f'{server.origin}/api/model-configurations', json={
                    'source': 'user_declared', 'configuration_name': 'Custom',
                    'base_url': draft['base_url'], 'model_id': 'model-a',
                    'wire_api': 'openai_responses', 'authentication': 'bearer_api_key',
                    'api_key': 'saved-discovery-secret', 'context_tokens': 300_000,
                    'max_output_tokens': 8192, 'tool_call': True, 'input_modalities': ['text'],
                    'reasoning': {'kind': 'provider_default'},
                }) as response:
                    assert response.status == 201
                    saved_id = (await response.json())['model_configuration']['id']
                original = settings.path.read_bytes()
                draft['connection_id'] = saved_id
                for changes, expected_key in [
                    ({}, 'saved-discovery-secret'),
                    ({'base_url': 'https://other.example/v1'}, None),
                    ({'base_url': 'https://other.example/v1', 'api_key': 'new-discovery-secret'}, 'new-discovery-secret'),
                    ({'authentication': 'none'}, None),
                    ({'authentication': 'none', 'api_key': 'ignored-secret'}, None),
                ]:
                    query = {**draft, **changes}
                    async with client.post(endpoint, json=query) as response:
                        assert response.status == 200
                        assert 'secret' not in await response.text()
                    assert discover.await_args.kwargs['api_key'] == expected_key
                    assert settings.path.read_bytes() == original
                discover.side_effect = http_server_module.ModelDiscoveryFailure('HTTP 404: model listing unsupported')
                async with client.post(endpoint, json=draft) as response:
                    assert response.status == 502
                    assert (await response.json())['error']['code'] == 'MODEL_DISCOVERY_FAILED'
                assert settings.path.read_bytes() == original
                for invalid in ({**draft, 'base_url': 'file:///tmp/models'}, {**draft, 'api_key': 123}, {**draft, 'authentication': 'other'}):
                    async with client.post(endpoint, json=invalid) as response:
                        assert response.status == 400
        finally:
            await server.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("preference,route", [("input_suggestions", "input-suggestions"), ("cache_warming", "cache-warming")])
def test_ephemeral_setting_is_user_level_and_validated(tmp_path, preference, route):
    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara")
        deps = _model_server_dependencies()
        store = LocalSettingsStore(tmp_path / "home" / "local-settings.yaml")
        deps["settings"] = store
        sessions = _Sessions()
        invalidate = AsyncMock()
        setattr(sessions, "invalidate_" + preference, invalidate)
        server = LocalHttpServer(
            sessions=cast(LocalSessionController, sessions),
            bridge=cast(RendererBridge, _Bridge()), static_root=tmp_path,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **deps,
        )
        await server.start()
        try:
            async with ClientSession(headers={
                "X-Pulsara-Connection-Id": "connection-1",
                "X-Pulsara-Connection-Generation": "1",
            }) as client:
                url = server.origin + "/api/local-settings/" + route
                async with client.get(server.origin + "/api/local-settings") as response:
                    assert (await response.json())["local_settings"][preference + "_enabled"] is False
                for enabled in (False, True):
                    async with client.put(url, json={"enabled": enabled}) as response:
                        assert response.status == 200
                        assert await response.json() == {"enabled": enabled}
                    assert getattr(store.read(), preference + "_enabled") is enabled
                    async with client.get(server.origin + "/api/local-settings") as response:
                        assert (await response.json())["local_settings"][preference + "_enabled"] is enabled
                invalidate.assert_awaited_once_with()
                for malformed in ({}, {"enabled": 0}, {"enabled": "false"}, {"enabled": False, "extra": True}):
                    async with client.put(url, json=malformed) as response:
                        assert response.status == 400
                    assert getattr(store.read(), preference + "_enabled") is True
        finally:
            await server.aclose()

    asyncio.run(exercise())


def test_user_capability_http_preserves_dynamic_mcp_package_named_fields(tmp_path, monkeypatch):
    import yaml
    from time import monotonic
    from pulsara_agent.plugins.contracts import InstallLocalPluginRequest, InspectLocalPluginsRequest, PluginScopeKind
    from tests.test_capability_management_preparation import preparation

    async def exercise():
        (tmp_path / "index.html").write_text("Pulsara", encoding="utf-8")
        monkeypatch.setenv("PULSARA_HOME", str(tmp_path))
        path = tmp_path / "mcp.yaml"
        path.write_text(yaml.safe_dump({"servers": {
            "stdio": {"transport": {"type": "stdio", "command": "echo", "env": {"package_install_id": "plain-env"}}},
            "http": {"transport": {"type": "streamable_http", "endpoint": "https://example.test/mcp"}, "public_headers": {"package_install_id": "plain-header"}},
            "secret": {"transport": {"type": "stdio", "command": "echo", "secret_env": {"package_install_id": {"source": "environment", "name": "MCP_TEST_REFERENCE"}}}},
        }}))
        configs = mcp_config.load_mcp_server_configs(user_config_path=path)
        owner = preparation(tmp_path)
        source = tmp_path / "plugin-source"
        source.mkdir()
        (source / "plugin.json").write_text(json.dumps({"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json", "name": "example"}))
        (source / "mcp.json").write_text(json.dumps({"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcpServers": {
            "stdio": {"type": "stdio", "command": "node", "env": {"package_install_id": "plugin-env"}},
            "http": {"type": "streamable-http", "url": "https://example.test/mcp", "headers": {"package_install_id": "plugin-header"}},
        }}))
        installed = await owner.plugins.install_local_plugin(InstallLocalPluginRequest(source, PluginScopeKind.USER, monotonic() + 10), connections=owner.mcp)
        assert installed.disposition.value == "INSTALLED"
        package_id = installed.package_install_id
        monkeypatch.setattr(session_capabilities_module, "_inspect_user_skills", lambda: {"items": [], "issues": [], "roots": []})
        controller = object.__new__(LocalSessionController)
        controller._lock = asyncio.Lock()
        controller._operations = {}
        controller._by_session = {}
        async def inspect_plugins():
            return await asyncio.to_thread(owner.plugins.inspect_local_plugins, InspectLocalPluginsRequest(monotonic() + 10))
        controller.core = SimpleNamespace(mcp_management=SimpleNamespace(
            load_configs=lambda: configs,
            settings=owner.mcp.settings,
        ), inspect_user_plugins=inspect_plugins)
        sessions = _Sessions()
        sessions.inspect_user_capabilities = controller.inspect_user_capabilities
        server = LocalHttpServer(sessions=cast(LocalSessionController, sessions),
            bridge=cast(RendererBridge, _Bridge()), static_root=tmp_path,
            requested_port=0, is_ready=lambda: True, is_draining=lambda: False,
            **_model_server_dependencies())
        await server.start()
        try:
            async with ClientSession(headers={"X-Pulsara-Connection-Id": "connection-1", "X-Pulsara-Connection-Generation": "1"}) as client:
                async with client.get(f"{server.origin}/api/capabilities") as response:
                    assert response.status == 200, await response.text()
                    payload = await response.json()
            configs_by_id = {item["id"]: item["config"] for item in payload["mcp"]["servers"]}
            assert configs_by_id["stdio"]["transport"]["env"]["package_install_id"] == "plain-env"
            assert configs_by_id["http"]["public_headers"]["package_install_id"] == "plain-header"
            assert configs_by_id["secret"]["transport"]["secret_env"]["package_install_id"] == {"source": "environment", "name": "MCP_TEST_REFERENCE"}
            plugin = payload["plugins"]["items"][0]
            assert plugin["package_install_id"] == {"visibility": "VISIBLE", "value": package_id}
            connections = {item["server_id"]: item["config"] for item in plugin["mcp_connections"]}
            assert connections["stdio"]["transport"]["env"]["package_install_id"] == "plugin-env"
            assert connections["http"]["public_headers"]["package_install_id"] == "plugin-header"
            owner.plugins._credential_boundary.rotate_sync(package_id)
            async with ClientSession(headers={"X-Pulsara-Connection-Id": "connection-1", "X-Pulsara-Connection-Generation": "1"}) as client:
                async with client.get(f"{server.origin}/api/capabilities") as response:
                    assert response.status == 200, await response.text()
                    withheld = await response.json()
            assert withheld["plugins"]["items"][0]["package_install_id"] == {"visibility": "WITHHELD"}
            assert package_id not in json.dumps(withheld)
            connections = {item["server_id"]: item["config"] for item in withheld["plugins"]["items"][0]["mcp_connections"]}
            assert connections["stdio"]["transport"]["env"]["package_install_id"] == "plugin-env"
            assert connections["http"]["public_headers"]["package_install_id"] == "plugin-header"
        finally:
            await server.aclose()
            await owner.mcp.aclose()
    asyncio.run(exercise())
