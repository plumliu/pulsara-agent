from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from time import monotonic
from types import SimpleNamespace

import psycopg
import pytest

from pulsara_agent.conversation_kernel import host_management
from pulsara_agent.identity import random_id
from pulsara_agent.llm.model_connections import model_call_binding_to_dict
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from pulsara_agent.workspace_identity import HostWorkspaceInput, resolve_workspace
from tests.support.model_config import test_model_binding as model_binding
from tests.test_compaction_host_lifecycle import TextModel
from tests.test_session_tab_close import connect, connection_headers, tab_service, wait_until


pytestmark = pytest.mark.postgres


def watch_inspector(monkeypatch, repository, *, capture=lambda: True):
    provider = repository.connection_provider
    original = provider.connection
    transactions = []

    @contextmanager
    def connection(**kwargs):
        with original(**kwargs) as physical:
            if kwargs["lane"] != PostgresConnectionLane.INSPECTOR or not capture():
                yield physical
                return
            statements = []
            transactions.append(statements)

            def execute(statement, parameters=None, **options):
                cursor = physical.execute(statement, parameters, **options)
                columns = [column.name for column in cursor.description]
                index = columns.index("id")
                result = cursor.pgresult
                ids = [result.get_value(row, index).decode() for row in range(result.ntuples)]
                statements.append((columns, parameters, ids))
                return cursor

            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(provider, "connection", connection)
    return transactions


def test_http_create_reads_one_exact_summary_for_concurrent_quick_and_project_sessions(
    tmp_path, monkeypatch, isolated_migrated_postgres_database,
):
    async def scenario():
        async with tab_service(
            tmp_path, monkeypatch, isolated_migrated_postgres_database, TextModel(),
        ) as (sessions, existing, origin, client, _):
            repository = await sessions.core._ensure_resources()
            project = tmp_path / "project"
            project.mkdir()
            binding = model_call_binding_to_dict(model_binding(sessions.core._model_runtime))

            async def create(body):
                async with client.post(origin + "/api/sessions", json=body) as response:
                    assert response.status == 201, await response.text()
                    return (await response.json())["session"]

            async def listed():
                async with client.get(origin + "/api/sessions") as response:
                    assert response.status == 200
                    return {item["id"]: item for item in (await response.json())["sessions"]}

            with monkeypatch.context() as patch:
                in_response_read = ContextVar("in_response_read", default=False)
                exact_summary = sessions.read_open_session_summary

                async def read_for_create(session_id):
                    token = in_response_read.set(True)
                    try:
                        return await exact_summary(session_id)
                    finally:
                        in_response_read.reset(token)

                # Creation itself issues inspector reads before building its response.
                transactions = watch_inspector(patch, repository, capture=in_response_read.get)
                patch.setattr(sessions, "read_open_session_summary", read_for_create)
                quick, opened = await asyncio.gather(
                    create({"workspace_kind": "quick", "model_call_binding": binding}),
                    create({"workspace_kind": "project", "workspace_path": str(project)}),
                )
                assert len(transactions) == 2
                exact_ids = set()
                for statements in transactions:
                    [(_, parameters, [selected])] = statements
                    assert selected in parameters
                    exact_ids.add(selected)
                assert exact_ids == {quick["id"], opened["id"]}
                assert quick["model_call_binding"] == binding
                assert quick["workspace"]["kind"] == "quick"
                assert opened["workspace"]["path"] == str(project.resolve())
                assert opened["workspace"]["kind"] == "project"
                assert all(row["live"] and row["can_archive"] for row in (quick, opened))
                assert all(not row["tab_unload_pending"] and row["subagent_count"] == 0 for row in (quick, opened))

            with monkeypatch.context() as patch:
                transactions = watch_inspector(patch, repository)
                found = await listed()
                assert set(found) == {existing.session_id, *exact_ids}
                assert found[quick["id"]] == quick
                assert found[opened["id"]] == opened
                [[(columns, _, selected)]] = transactions
                assert "archive_idle" in columns
                assert sorted(selected) == sorted(found)

            query = host_management._list_resumable_session_rows_across_workspaces
            missing_reads = []

            def lose_exact_row(repository, domain, lifecycle, deadline, session_id, local_ids):
                if session_id is not None:
                    missing_reads.append(session_id)
                    domain = "other-domain"
                return query(repository, domain, lifecycle, deadline, session_id, local_ids)

            with monkeypatch.context() as patch:
                patch.setattr(host_management, "_list_resumable_session_rows_across_workspaces", lose_exact_row)
                async with client.post(origin + "/api/sessions", json={"workspace_kind": "quick"}) as response:
                    assert response.status == 409
                    assert (await response.json())["error"]["code"] == "LOCAL_RUNTIME_ERROR"

            [created_but_unread] = missing_reads
            assert set(await listed()) == {*found, created_but_unread}

            async def read_after_host_close(session_id):
                owner = await connect(client, origin, session_id)
                async with client.post(
                    f"{origin}/api/sessions/{session_id}/close", json={}, headers=connection_headers(owner),
                ) as response:
                    assert response.status == 202, await response.text()
                await wait_until(
                    lambda: session_id not in sessions._by_session and session_id not in sessions._operations
                )
                return await exact_summary(session_id)

            with monkeypatch.context() as patch:
                patch.setattr(sessions, "read_open_session_summary", read_after_host_close)
                closed = await create({"workspace_kind": "quick"})
            assert not closed["live"] and not closed["tab_unload_pending"]
            assert closed["can_archive"]
            assert (await listed())[closed["id"]] == closed

    asyncio.run(scenario())


def test_http_archived_catalog_queries_only_its_roots_and_preserves_tie_order(
    tmp_path, monkeypatch, isolated_migrated_postgres_database,
):
    async def scenario():
        db = isolated_migrated_postgres_database
        async with tab_service(tmp_path, monkeypatch, db, TextModel()) as (sessions, host, origin, client, _):
            repository = await sessions.core._ensure_resources()

            async def archived(expected_rows):
                with monkeypatch.context() as patch:
                    transactions = watch_inspector(patch, repository)
                    async with client.get(origin + "/api/sessions/archived") as response:
                        assert response.status == 200
                        result = (await response.json())["sessions"]
                    [[(columns, parameters, selected)]] = transactions
                    assert "archive_idle" not in columns
                    assert parameters == ("u_local", "ARCHIVED")
                    assert len(selected) == expected_rows
                    assert selected == [row["id"] for row in result]
                    return result

            def create_archived_root(domain):
                session_id = random_id("session")
                workspace = resolve_workspace(HostWorkspaceInput(
                    workspace_kind="transient", workspace_root=tmp_path / session_id,
                    display_label="Archive fixture", memory_domain_id=domain,
                ))
                guard = repository.acquire_host_writer(
                    intent="NEW", session_id=session_id, workspace_id=workspace.workspace_key,
                    workspace_kind=workspace.workspace_kind, workspace_root=str(workspace.workspace_root),
                    workspace_label=workspace.display_label, memory_domain_id=domain,
                    writer_owner_id=random_id("host"), lease_seconds=60, deadline_monotonic=monotonic() + 30,
                ).guard
                assert repository.archive_session(
                    session_id=session_id, memory_domain_id=domain, closed_writer=guard,
                    deadline_monotonic=monotonic() + 30,
                ) == "ARCHIVED"
                return session_id, workspace.workspace_key

            assert await archived(0) == []
            root, workspace = create_archived_root("u_local")
            other, _ = create_archived_root("u_local")
            foreign, _ = create_archived_root("outside-archive")
            child = random_id("session")
            updated = datetime(2026, 1, 1, tzinfo=timezone.utc)
            with psycopg.connect(db.admin_dsn) as connection:
                connection.execute(
                    """INSERT INTO pulsara_v3.sessions
                       (id,root_session_id,workspace_id,memory_domain_id,lifecycle,writer_generation)
                       VALUES (%s,%s,%s,'u_local','ARCHIVED',1)""",
                    (child, root, workspace),
                )
                connection.execute("UPDATE pulsara_v3.sessions SET updated_at=%s WHERE id=ANY(%s)",
                                   (updated, [root, other]))
            result = await archived(2)
            assert [item["id"] for item in result] == sorted([root, other])
            assert {item["id"] for item in result}.isdisjoint({foreign, child, host.session_id})
            assert all(item["lifecycle"] == "ARCHIVED" and not item["live"] for item in result)
            assert all(datetime.fromisoformat(item["updated_at"]) == updated for item in result)
            assert {item["id"]: item["subagent_count"] for item in result} == {root: 1, other: 0}
            assert all("can_archive" not in item and "tab_unload_pending" not in item for item in result)

            async with client.post(f"{origin}/api/sessions/{root}/unarchive", json={}) as response:
                assert response.status == 200, await response.text()
            assert [item["id"] for item in await archived(1)] == [other]

    asyncio.run(scenario())
