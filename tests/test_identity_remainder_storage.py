"""Clean-v0 must enforce identities even for direct database writers."""

import psycopg
from psycopg import sql
from psycopg.types.json import Json, Jsonb
import pytest

from pulsara_agent.identity import random_id
from pulsara_agent.conversation_kernel.tool_invocations import (
    ToolInvocationSource,
    ToolInvocationSourceKind,
)


@pytest.fixture
def stored_result(isolated_migrated_postgres_database):
    from psycopg.rows import dict_row

    from pulsara_agent.conversation_kernel.repository import (
        ConversationKernelRepository,
    )
    from tests.support.postgres import verified_postgres_provider
    from tests.test_conversation_fork import new_session
    from tests.test_entry_projection_batch import _tool_outcome

    db = isolated_migrated_postgres_database
    repository = ConversationKernelRepository(
        verified_postgres_provider(db.runtime_dsn)
    )
    lease = new_session(repository)
    entry_id = _tool_outcome(repository, lease)
    with psycopg.connect(db.admin_dsn, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT * FROM pulsara_v3.tool_results WHERE session_id=%s AND result_entry_id=%s",
            (lease.guard.session_id, entry_id),
        ).fetchone()
        yield conn, row


@pytest.mark.postgres
def test_clean_v0_identity_checks_reject_malformed_rows(stored_result):
    conn, row = stored_result
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "UPDATE pulsara_v3.tool_invocations SET id=%s WHERE id=%s",
            ("call:bad", row["invocation_id"]),
        )

    def publish(identity, verification):
        return conn.execute(
            """UPDATE pulsara_v3.tool_execution_attempts
               SET remote_identity=%s, remote_identity_verification=%s,
                   remote_identity_published_at=now()
               WHERE id=%s RETURNING remote_identity, remote_identity_verification""",
            (identity, verification, row["attempt_id"]),
        ).fetchone()

    process, tool = random_id("process"), random_id("mcp-tool")
    digest = "sha256:" + "a" * 64
    for identity, verification in ((tool, None), (process, digest)):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            publish(identity, verification)
    for identity, verification in ((tool, digest), (process, None)):
        with conn.transaction(force_rollback=True):
            assert publish(identity, verification) == {
                "remote_identity": identity,
                "remote_identity_verification": verification,
            }
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_invocation_validates_local_identities_without_constraining_provider_id():
    valid = dict(
        invocation_id=random_id("call"),
        kind=ToolInvocationSourceKind.MODEL_TOOL_CALL,
        turn_id=random_id("turn"),
        assistant_entry_id=random_id("entry"),
        tool_call_id="provider/opaque call id",
    )
    assert ToolInvocationSource(**valid).tool_call_id == "provider/opaque call id"
    for field, invalid in [
        ("invocation_id", "call:bad"),
        ("turn_id", random_id("entry")),
        ("assistant_entry_id", random_id("turn")),
    ]:
        with pytest.raises(ValueError):
            ToolInvocationSource(**(valid | {field: invalid}))


@pytest.mark.postgres
def test_result_identity_and_public_value_shapes_reject_invalid_direct_writes(
    stored_result,
):
    conn, accepted = stored_result
    # Exercise INSERT checks without the write-once projection trigger on UPDATE.
    conn.execute("DELETE FROM pulsara_v3.tool_results WHERE id=%s", (accepted["id"],))
    insert = sql.SQL("INSERT INTO pulsara_v3.tool_results ({}) VALUES ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, accepted)),
        sql.SQL(", ").join(sql.Placeholder() for _ in accepted),
    )

    def write(**changes):
        candidate = accepted | changes
        candidate["public_fields"] = Json(candidate["public_fields"])
        candidate["result_facts"] = Jsonb(candidate["result_facts"])
        return conn.execute(insert, tuple(candidate.values()))

    for changes in (
        {"id": "result:bad"},
        {"id": random_id("entry")},
        {"public_fields": []},
        {"result_facts": []},
    ):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            write(**changes)
    assert write().rowcount == 1
    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
