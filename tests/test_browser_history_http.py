"""Browser history HTTP uses cold authorization, exact cuts and byte budgets."""

import asyncio
from contextlib import contextmanager
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from psycopg import IsolationLevel
import pytest

from pulsara_agent.desktop_app import session_controller as controller_module
from pulsara_agent.desktop_app.http_server import LocalHttpServer
from pulsara_agent.desktop_app.session_controller import LocalSessionController
from pulsara_agent.identity import random_id
from pulsara_agent.storage.postgres_connection_provider import PostgresConnectionLane
from pulsara_agent.terminal_protocol.generated_v3 import terminal_kernel_v3_pb2 as wire
from tests.test_conversation_fork import new_session, repo as repo, rows, turn
from tests.test_turn_interruption_history import stop


def _history_app(provider):
    controller = object.__new__(LocalSessionController)
    controller.memory_domain_id = "u_local"
    controller.core = SimpleNamespace(
        _ensure_resources=AsyncMock(return_value=SimpleNamespace(connection_provider=provider)),
        _canonical_deadline=lambda: monotonic() + 30,
    )
    surface = object.__new__(LocalHttpServer)
    surface.sessions = controller
    surface.bridge = SimpleNamespace(require_chat_controller=AsyncMock(
        side_effect=AssertionError("history must not require attachment")
    ))
    app = web.Application(middlewares=[surface._errors, surface._chat_write_admission])
    for operation in ("history", "window", "context"):
        app.router.add_post("/api/sessions/{session_id}/history/" + operation, surface._cold_history_action)
    return app, surface.bridge.require_chat_controller


def test_older_history_http_authorizes_and_preserves_exact_uint64(monkeypatch):
    calls = []
    sentinel = object()

    class Reader:
        def __init__(self, provider):
            assert provider is sentinel

        def authorize_session(self, **kwargs):
            calls.append(("authorize", kwargs))
            assert kwargs["memory_domain_id"] == "u_local"

        def history_page(self, **kwargs):
            calls.append(("history", kwargs))
            return wire.HistoryPageResponse()

    monkeypatch.setattr(controller_module, "CanonicalProtocolReader", Reader)

    async def exercise():
        app, attachment = _history_app(sentinel)
        async with TestClient(TestServer(app)) as client:
            for event_cut in ("0", str(2**53 + 3)):
                cursor = {"session_id": "current", "cut_sequence": str(2**53 + 1),
                          "entry_sequence": str(2**53), "event_sequence_cut": event_cut}
                response = await client.post("/api/sessions/current/history/history", json={
                    "cursor": cursor, "maximum_entries": 7, "maximum_serialized_bytes": 2048,
                })
                assert response.status == 200
                assert [kind for kind, _ in calls[-2:]] == ["authorize", "history"]
                sent = calls[-1][1]
                assert sent["event_sequence_cut"] == int(event_cut)
                assert sent["cut_sequence"] == 2**53 + 1
                assert sent["before_entry_sequence"] == 2**53
                assert sent["maximum_serialized_bytes"] == 2048
                assert sent["maximum_entries"] == 7
        attachment.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.postgres
def test_cold_history_http_authorizes_in_the_read_transaction(repo):
    guard = new_session(repo).guard
    session_id = guard.session_id
    answers = [turn(repo, guard, f"question {index}")[2] for index in range(6)]
    for index in range(2):
        turn_id, _, _ = turn(repo, guard, f"interrupted {index}", finish=False)
        stop(repo, guard, turn_id)
    event_ids = [row["event_id"] for row in rows(repo, """
        SELECT event_id FROM pulsara_v3.agent_events
        WHERE session_id=%s AND event_type='TurnInterrupted' ORDER BY event_sequence
        """, (session_id,))]
    assert len(event_ids) == 2
    foreign_session = repo.acquire_host_writer(
        intent="NEW", session_id=random_id("session"), workspace_id=random_id("workspace"),
        memory_domain_id="foreign", writer_owner_id=random_id("host"), lease_seconds=300,
        deadline_monotonic=monotonic() + 30,
    ).guard.session_id
    transactions = []
    sessions, entries = rows(repo, """
        SELECT 'pulsara_v3.sessions'::regclass::oid AS sessions,
               'pulsara_v3.transcript_entries'::regclass::oid AS entries
    """)[0].values()

    @contextmanager
    def trace_connection(**kwargs):
        assert kwargs["lane"] is PostgresConnectionLane.INSPECTOR
        assert kwargs["isolation_level"] is IsolationLevel.REPEATABLE_READ
        with repo.connection_provider.connection(**kwargs) as native:
            reads = []
            execute = native.execute

            def observe(*args, **options):
                cursor = execute(*args, **options)
                result = cursor.pgresult
                # libpq reports the source table of each returned column,
                # even when the domain check selected no rows.
                reads.append(({result.ftable(i) for i in range(result.nfields)}, result.ntuples))
                return cursor

            reader = controller_module.CanonicalProtocolReader
            with patch.object(native, "execute", observe), patch.object(
                reader, "authorized_session", wraps=reader.authorized_session,
            ) as authorize:
                transactions.append((native, authorize, reads))
                yield native

    async def exercise():
        app, attachment = _history_app(SimpleNamespace(connection=trace_connection))
        async with TestClient(TestServer(app)) as client:
            async def request(target, operation, body, status, *, authorized=True, before_auth=False):
                transactions.clear()
                response = await client.post(f"/api/sessions/{target}/history/{operation}", json=body)
                result = await response.json()
                assert response.status == status, result
                if before_auth:
                    assert transactions == []
                else:
                    [(native, authorize, reads)] = transactions
                    authorize.assert_called_once_with(native, target, "u_local")
                    assert reads[0] == ({sessions}, int(authorized))
                    if not authorized or status == 400:
                        assert len(reads) == 1
                    elif status == 200:
                        assert any(entries in tables for tables, _ in reads[1:])
                if status in {400, 404, 409, 413}:
                    assert result["error"]["code"] == {
                        400: "BAD_REQUEST", 404: "LOCAL_RESOURCE_NOT_FOUND",
                        409: "HISTORY_CUT_CONFLICT", 413: "RESOURCE_EXHAUSTED",
                    }[status]
                return result

            window = await request(session_id, "window", {
                "anchor_entry_id": answers[2], "maximum_entries": "3", "maximum_serialized_bytes": "4096",
            }, 200)
            assert window["anchor_entry_id"] == answers[2]
            assert [entry["entry_sequence"] for entry in window["entries"]] == ["5", "6", "7"]
            assert window["older_cursor"]["event_sequence_cut"] == window["event_sequence_cut"]
            cuts = {key: window[key] for key in ("cut_sequence", "event_sequence_cut")}
            current = await request(session_id, "context", {"entry_ids": [answers[2]]}, 200)
            assert current["entry_ids"] == [answers[2]]
            frozen = await request(session_id, "context", {
                "entry_ids": [answers[2]], "maximum_serialized_bytes": "4096", **cuts,
            }, 200)
            assert frozen == current
            boundaries = await request(session_id, "context", {
                "entry_ids": [], "boundary_event_ids": event_ids,
            }, 200)
            assert [row["event_id"] for row in boundaries["boundary_entries"]] == event_ids

            future = (await asyncio.to_thread(turn, repo, guard, "after the saved cut"))[2]
            assert await request(session_id, "context", {"entry_ids": [answers[2]], **cuts}, 200) == frozen
            await request(session_id, "context", {"entry_ids": [future], **cuts}, 409)
            await request(session_id, "context", {"entry_ids": answers, "maximum_serialized_bytes": 1024}, 413)
            await request(session_id, "context", {
                "entry_ids": [], "cut_sequence": str(2**53 + 1), "event_sequence_cut": str(2**53 + 3),
            }, 409)
            await request(session_id, "context", {"entry_ids": [], "cut_sequence": "1", "event_sequence_cut": "0"}, 409)
            await request(foreign_session, "context", {"entry_ids": [answers[2]]}, 404, authorized=False)

            for operation, body in (
                ("window", {"cursor": None, "maximum_entries": "bad"}),
                ("context", {"entry_ids": [], "boundary_event_ids": None}),
                ("context", {"entry_ids": [], "boundary_event_ids": "event-one"}),
                ("context", {"entry_ids": [], "boundary_event_ids": 7}),
                ("context", {"entry_ids": [], "cut_sequence": "1"}),
                ("context", {"entry_ids": [], "cut_sequence": "1", "event_sequence_cut": None}),
                ("context", {"entry_ids": [], "cut_sequence": True, "event_sequence_cut": "0"}),
            ):
                for target in (session_id, foreign_session):
                    await request(target, operation, body, 400, before_auth=True)

            for operation, body in (
                ("window", {"anchor_entry_id": answers[2], "maximum_entries": "bad"}),
                ("window", {"anchor_entry_id": answers[2], "maximum_serialized_bytes": True}),
                ("window", {"anchor_entry_id": ""}),
                ("context", {"entry_ids": [answers[2]], "maximum_serialized_bytes": None}),
                ("context", {"entry_ids": None}),
                ("context", {"entry_ids": [], "boundary_event_ids": [True]}),
            ):
                await request(session_id, operation, body, 400)
                await request(foreign_session, operation, body, 404, authorized=False)
        attachment.assert_not_awaited()

    asyncio.run(exercise())
