"""Protocol-v3 read model over the canonical relational kernel.

Every public read is produced from one read-only repeatable-read transaction.
Occurrence rows select a closed projection branch but never prove canonical
subjects; the subject relation is loaded and validated independently.
"""

from __future__ import annotations

from pulsara_agent.conversation_kernel.interruption import (
    read_executed_notices,
    read_imported_notices,
    TurnInterruptionNotice,
)
from dataclasses import asdict
from pulsara_agent.identity import derive_id, is_valid_id
from pulsara_agent.conversation_kernel.repository import ConversationKernelConflict

import codecs
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from google.protobuf.message import Message
from google.protobuf.json_format import MessageToDict
from psycopg import IsolationLevel
from psycopg.pq import Format
from psycopg.rows import dict_row

from pulsara_agent.conversation_kernel.root_status import LATEST_ROOT_TURN_SQL
from pulsara_agent.conversation_kernel.vocabulary import (
    COMMITTED_EVENT_DESCRIPTORS,
    CommittedEventType,
)
from pulsara_agent.conversation_kernel.limits import STAGE2_LIMITS
from pulsara_agent.llm.provider_replay import (
    MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES,
    ProviderAssistantReplayCodecKind,
    ProviderVisibleReasoningBlock,
    project_provider_visible_reasoning,
)
from pulsara_agent.ports.live_agent_event import ReasoningPresentationKind
from pulsara_agent.primitives.context import (
    FrozenJsonObjectFact,
    canonical_json_bytes,
    freeze_json,
)
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.primitives.plan_workflow import (
    PLAN_INTERACTION_WAIT_SECONDS,
    extract_plan_draft,
    extract_plan_question,
)
from pulsara_agent.storage.postgres_connection_provider import (
    PostgresConnectionLane,
    VerifiedPostgresConnectionProviderProtocol,
)
from pulsara_agent.terminal_protocol.generated_v3 import terminal_kernel_v3_pb2 as wire


MAXIMUM_SNAPSHOT_ENTRIES = STAGE2_LIMITS.snapshot_hard_entries
MAXIMUM_CONTROL_ITEMS = STAGE2_LIMITS.snapshot_hard_control_items
MAXIMUM_OBSERVATION_EVENTS = STAGE2_LIMITS.committed_observation_hard_events
MAXIMUM_OBSERVATION_BYTES = STAGE2_LIMITS.committed_observation_hard_bytes
MAXIMUM_SNAPSHOT_BYTES = STAGE2_LIMITS.snapshot_hard_bytes
MAXIMUM_HISTORY_PAGE_BYTES = STAGE2_LIMITS.history_page_hard_bytes
MAXIMUM_TOOL_ARGUMENT_PREVIEW_BYTES = STAGE2_LIMITS.tool_argument_display_hard_bytes
MAXIMUM_REASONING_INLINE_BYTES = STAGE2_LIMITS.inline_content_hard_bytes
# SHA-256 has a fixed-width ASCII representation. Include its protobuf field
# when quoting candidates; only the selected snapshot needs to be hashed.
_SNAPSHOT_FINGERPRINT_WIRE_BYTES = wire.CanonicalSessionSnapshot(
    snapshot_fingerprint="sha256:" + "0" * 64
).ByteSize()
_ENTRY_ROOT_FINAL_SQL = """
CASE e.entry_owner_kind
  WHEN 'EXECUTED_TURN' THEN t.status IN ('COMPLETED', 'INTERRUPTED') AND t.final_entry_id=e.id
  WHEN 'IMPORTED_HISTORY' THEN g.status IN ('COMPLETED', 'INTERRUPTED') AND g.final_entry_id=e.id
  ELSE FALSE
END
"""


def browser_history_uint64(value: object, label: str) -> int:
    """Accept exact JSON/protobuf integers, never rounded floats or booleans."""
    if type(value) is int:
        result = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        result = int(value)
    else:
        raise ValueError(f"{label} must be an exact uint64")
    if not 0 <= result <= (1 << 64) - 1:
        raise ValueError(f"{label} must be an exact uint64")
    return result


def browser_tool_output_request(body: Mapping[str, object]) -> wire.ReadToolOutputRequest:
    """Build the same exact text request for live and cold browser readers."""
    if set(body) - {"result_entry_id", "position", "max_chars"}:
        raise ValueError("unknown tool output request fields")
    entry_id = body.get("result_entry_id")
    if not is_valid_id(entry_id, "entry"):
        raise ValueError("tool output requires a canonical entry ID")
    position = body.get("position", {"line": 1, "char_offset": 0})
    if not isinstance(position, Mapping) or set(position) - {"line", "char_offset"}:
        raise ValueError("tool output position must contain line and char_offset")
    line = browser_history_uint64(position.get("line", 1), "output line")
    column = browser_history_uint64(position.get("char_offset", 0), "output column")
    maximum = browser_history_uint64(body.get("max_chars", 32_000), "output page size")
    if line < 1 or not 1 <= maximum <= 32_000:
        raise ValueError("tool output page is outside its browser resource boundary")
    return wire.ReadToolOutputRequest(result_entry_id=entry_id,
        position=wire.ToolOutputTextPosition(line=line, char_offset=column), max_chars=maximum)


def _browser_wire(message: Message) -> dict[str, object]:
    return MessageToDict(message, preserving_proto_field_name=True)


def _browser_json_size(value: object) -> int:
    # Match aiohttp's default JSON encoder, including escaping and separators.
    return len(json.dumps(value).encode("utf-8"))


def _browser_coverage(rows) -> dict[str, str]:
    return {
        "first_entry_sequence": str(rows[0]["entry_sequence"]) if rows else "0",
        "last_entry_sequence": str(rows[-1]["entry_sequence"]) if rows else "0",
    }


class CanonicalProtocolResourceExhausted(RuntimeError):
    """A closed snapshot section cannot be represented within its hard cap."""


class CanonicalProtocolGap(RuntimeError):
    """The requested committed suffix cannot be returned completely."""


class CanonicalQueueContentNotPending(KeyError):
    """An exact queue item exists, but no longer authorizes pending-body reads."""

    def __init__(
        self,
        *,
        queue_item_id: str,
        status: str,
        consumed_entry_id: str | None,
    ) -> None:
        super().__init__(queue_item_id)
        self.queue_item_id = queue_item_id
        self.status = status
        self.consumed_entry_id = consumed_entry_id


@dataclass(frozen=True, slots=True)
class CanonicalObservationBatch:
    through_event_sequence: int
    projections: tuple[wire.CommittedObservationProjection, ...]
    gap_reason: str | None = None


def _enum_name(value: CommittedEventType) -> str:
    result: list[str] = []
    for character in value.value:
        if character.isupper() and result:
            result.append("_")
        result.append(character.upper())
    return "".join(result)


_COMMITTED_ENUM = {
    item.value: getattr(wire, _enum_name(item)) for item in CommittedEventType
}
_ENTRY_TYPES = frozenset(
    {
        CommittedEventType.USER_MESSAGE_ACCEPTED.value,
        CommittedEventType.ASSISTANT_MESSAGE_ACCEPTED.value,
        CommittedEventType.ASSISTANT_TOOL_REQUEST_ACCEPTED.value,
        CommittedEventType.TOOL_RESULT_ACCEPTED.value,
        CommittedEventType.USER_STEER_ACCEPTED.value,
        CommittedEventType.TERMINAL_OBSERVATION_ACCEPTED.value,
        CommittedEventType.PLAN_CONTINUATION_ACCEPTED.value,
    }
)
_CONTROL_TYPES = frozenset(_COMMITTED_ENUM) - _ENTRY_TYPES
COMMITTED_PROJECTION_BRANCH_BY_TYPE: Mapping[str, str] = MappingProxyType(
    {
        event_type: (
            "IMMUTABLE_ENTRY"
            if event_type in _ENTRY_TYPES
            else "CURRENT_CONTROL"
        )
        for event_type in _COMMITTED_ENUM
    }
)

if len(_COMMITTED_ENUM) != 24 or len(COMMITTED_EVENT_DESCRIPTORS) != 24:
    raise RuntimeError(
        "Protocol v3 committed projection map must contain exact 24 types"
    )


class CanonicalProtocolReader:
    def __init__(
        self, connection_provider: VerifiedPostgresConnectionProviderProtocol
    ) -> None:
        self._provider = connection_provider

    def snapshot(
        self,
        *,
        session_id: str,
        maximum_entries: int,
        maximum_control_items: int,
        deadline_monotonic: float,
        maximum_serialized_bytes: int = MAXIMUM_SNAPSHOT_BYTES,
        preferred_history_entries: int = 0,
    ) -> wire.CanonicalSessionSnapshot:
        _bounded(maximum_entries, MAXIMUM_SNAPSHOT_ENTRIES, "snapshot entries")
        _bounded(maximum_control_items, MAXIMUM_CONTROL_ITEMS, "control items")
        if preferred_history_entries:
            _bounded(preferred_history_entries, maximum_entries, "preferred history entries")
        _bounded_bytes(
            maximum_serialized_bytes, MAXIMUM_SNAPSHOT_BYTES, "snapshot bytes"
        )
        with self._connection(deadline_monotonic) as connection:
            session = self._session(connection, session_id)
            cut = int(session["latest_entry_sequence"])
            rows = connection.execute(
                """
                SELECT e.*, EXISTS (
                  SELECT 1 FROM pulsara_v3.tool_execution_attempts a
                  LEFT JOIN pulsara_v3.tool_results r ON r.session_id=a.session_id AND r.attempt_id=a.id
                  WHERE a.session_id=e.session_id AND a.assistant_entry_id=e.id AND r.id IS NULL
                ) AS has_unresolved_tool_attempts
                FROM pulsara_v3.transcript_entries e
                WHERE e.session_id = %s AND e.entry_sequence <= %s
                ORDER BY e.entry_sequence DESC LIMIT %s
                """,
                (session_id, cut, maximum_entries + 1),
            ).fetchall()
            event_cut = int(session["latest_event_sequence"])
            # The repeatable-read transaction fixes every control field except
            # the unresolved attempts admitted by the growing entry window.
            # Read the session-wide sections once, then update only that slice.
            snapshot = self._snapshot_value(session=session, session_id=session_id,
                cut=cut, entries=(), control=wire.CanonicalControl(), has_older=bool(rows), notices=())
            control = self._control(
                connection,
                session_id=session_id,
                lifecycle=str(session["lifecycle"]),
                maximum_items=maximum_control_items,
                entry_sequence_floor=cut + 1,
                maximum_serialized_bytes=max(0, maximum_serialized_bytes
                    - snapshot.ByteSize() - _SNAPSHOT_FINGERPRINT_WIRE_BYTES - 8),
            )
            snapshot.control.CopyFrom(control)
            if snapshot.ByteSize() + _SNAPSHOT_FINGERPRINT_WIRE_BYTES > maximum_serialized_bytes:
                raise CanonicalProtocolResourceExhausted(
                    "canonical control cannot fit snapshot"
                )
            running_turn_ids = {turn.turn_id for turn in control.active_turns}
            if preferred_history_entries and session["root_session_id"] is None:
                maximum_entries = self._opening_history_entry_count(
                    connection, rows, control, preferred_history_entries, maximum_entries,
                )
            candidates = rows[:maximum_entries]
            relations = self._entry_relations(connection, candidates)
            for row, entry in self._entry_candidates(connection, candidates, relations):
                mounted = self._notices(
                    connection, session_id, event_cut, row, relations=relations,
                )
                # Repeated protobuf field sizes do not depend on item order.
                # Keep newest-first while admitting candidates, then reverse
                # once. Copying the growing transcript for every byte quote
                # otherwise makes a bounded page quadratic in content size.
                previous_control = wire.CanonicalControl()
                previous_control.CopyFrom(snapshot.control)
                previous_cursor = wire.HistoryCursor()
                had_cursor = snapshot.HasField("older_history_cursor")
                if had_cursor:
                    previous_cursor.CopyFrom(snapshot.older_history_cursor)
                previous_notices = len(snapshot.interruption_notices)
                snapshot.entries.add().CopyFrom(entry)
                snapshot.interruption_notices.extend(mounted)
                # The previous quote already covered RUNNING turns and every
                # newer entry. Lowering the floor can only add this exact row's
                # unresolved attempts, observed in the same RR transaction.
                if row["has_unresolved_tool_attempts"] and row["turn_id"] not in running_turn_ids:
                    self._set_tool_attempt_control(
                        snapshot.control,
                        connection,
                        session_id=session_id,
                        maximum_items=maximum_control_items,
                        entry_sequence_floor=entry.entry_sequence,
                    )
                if len(snapshot.entries) < len(rows):
                    snapshot.older_history_cursor.CopyFrom(wire.HistoryCursor(
                        session_id=session_id, cut_sequence=cut,
                        event_sequence_cut=event_cut,
                        entry_sequence=entry.entry_sequence,
                    ))
                else:
                    snapshot.ClearField("older_history_cursor")
                if snapshot.ByteSize() + _SNAPSHOT_FINGERPRINT_WIRE_BYTES > maximum_serialized_bytes:
                    del snapshot.entries[-1]
                    del snapshot.interruption_notices[previous_notices:]
                    snapshot.control.CopyFrom(previous_control)
                    if had_cursor:
                        snapshot.older_history_cursor.CopyFrom(previous_cursor)
                    else:
                        snapshot.ClearField("older_history_cursor")
                    if not snapshot.entries:
                        raise CanonicalProtocolResourceExhausted(
                            "one entry and its notices cannot fit snapshot"
                        )
                    break
            chronological = tuple(reversed(snapshot.entries))
            del snapshot.entries[:]
            snapshot.entries.extend(chronological)
            snapshot.snapshot_fingerprint = _fingerprint(
                "terminal-canonical-snapshot:v3", snapshot
            )
            return snapshot

    @staticmethod
    def _opening_history_entry_count(
        connection, rows, control, preferred_entries: int, maximum_entries: int,
    ) -> int:
        if len(rows) <= preferred_entries:
            return len(rows)

        active_ids = {turn.turn_id for turn in control.active_turns}
        if len(rows) > maximum_entries and rows[maximum_entries]["turn_id"] in active_ids:
            # This run already extends beyond a complete snapshot. Keep its
            # latest assistant text without reading earlier tool bodies.
            # Unsettled attempts remain available through current control.
            return CanonicalProtocolReader._opening_active_tail_count(
                connection, rows[:maximum_entries], active_ids, preferred_entries,
            )
        rows = rows[:maximum_entries]
        if control.active_turn_total_count != len(active_ids):
            return len(rows)
        if active_ids:
            # Keep each running turn's committed process contiguous: tool
            # results, Code Mode calls and live previews join to request rows.
            process_floor = max(
                (index for index, row in enumerate(rows, 1) if row["turn_id"] in active_ids),
                default=len(rows),
            )
            if process_floor == len(rows):
                return process_floor
            candidates = rows
        else:
            process_floor = 0
            latest = control.latest_root_turn.turn_id
            candidates = [row for row in rows[:preferred_entries] if row["turn_id"] == latest]

        # Inspect final ownership without hydrating the candidate bodies.
        # The active turn has no final yet. Include its latest preceding reply
        # when the reply is within the ordinary snapshot's admitted suffix.
        assistant_ids = [row["id"] for row in candidates if row["entry_kind"] == "ASSISTANT_MESSAGE"]
        if assistant_ids:
            final = connection.execute(
                f"""SELECT e.id FROM pulsara_v3.transcript_entries e
                    LEFT JOIN pulsara_v3.turns t ON e.session_id=t.session_id AND e.turn_id=t.id
                    LEFT JOIN pulsara_v3.imported_history_groups g
                      ON e.session_id=g.session_id AND e.imported_history_group_id=g.id
                    WHERE e.session_id=%s AND e.id=ANY(%s) AND ({_ENTRY_ROOT_FINAL_SQL})
                    ORDER BY e.entry_sequence DESC LIMIT 1""",
                (rows[0]["session_id"], assistant_ids),
            ).fetchone()
            if final is not None:
                reply_floor = next(index for index, row in enumerate(rows, 1) if row["id"] == final["id"])
                return max(preferred_entries, process_floor, reply_floor)
        return max(preferred_entries, process_floor) if active_ids else len(rows)

    @staticmethod
    def _opening_active_tail_count(connection, rows, active_ids: set[str], preferred_entries: int) -> int:
        assistant_ids = [
            row["id"] for row in rows if row["turn_id"] in active_ids
            and row["entry_kind"] in {"ASSISTANT_MESSAGE", "ASSISTANT_TOOL_REQUEST"}
        ]
        selected = preferred_entries
        if assistant_ids:
            latest_text = connection.execute(
                """SELECT e.id FROM pulsara_v3.transcript_entries e
                   WHERE e.session_id=%s AND e.id=ANY(%s) AND EXISTS (
                       SELECT 1 FROM pulsara_v3.content_parts p
                       LEFT JOIN pulsara_v3.blobs b ON b.id=p.blob_id
                       WHERE p.session_id=e.session_id AND p.entry_id=e.id AND p.type='text'
                         AND coalesce(octet_length(p.inline_value), b.logical_size)>0
                   )
                   ORDER BY e.entry_sequence DESC LIMIT 1""",
                (rows[0]["session_id"], assistant_ids),
            ).fetchone()
            if latest_text is not None:
                text_floor = next(index for index, row in enumerate(rows, 1) if row["id"] == latest_text["id"])
                selected = max(selected, text_floor)
        # A result at the older edge has its source outside the window.
        # Defer that prefix with its source when the newer suffix has a
        # canonical anchor. Keep the ordinary tail if it only has results.
        return next(
            (count for count in range(selected, 0, -1) if rows[count - 1]["entry_kind"] != "TOOL_RESULT"),
            selected,
        )

    @staticmethod
    def _notice_wire(notice: TurnInterruptionNotice) -> wire.TurnInterruptionNotice:
        values = asdict(notice)
        if values["public_detail"] is None:
            del values["public_detail"]
        return wire.TurnInterruptionNotice(**values)

    def _notices(
        self, connection, session_id: str, event_cut: int, row: Mapping[str, object],
        *, relations=None,
    ) -> tuple[wire.TurnInterruptionNotice, ...]:
        if relations is not None and not relations[str(row["id"])]["may_have_notice"]:
            return ()
        sequences = (int(row["entry_sequence"]),)
        if row["entry_owner_kind"] == "EXECUTED_TURN":
            facts = read_executed_notices(
                connection,
                session_id=session_id,
                event_cut=event_cut,
                entry_sequences=sequences,
            )
        else:
            facts = read_imported_notices(
                connection, session_id=session_id, entry_sequences=sequences
            )
        return tuple(
            self._notice_wire(n)
            for n in sorted(
                facts,
                key=lambda n: (
                    n.display_after_entry_sequence,
                    n.owner_kind,
                    n.owner_id,
                ),
            )
        )

    def authorize_session(self, *, session_id: str, memory_domain_id: str,
                          deadline_monotonic: float) -> Mapping[str, object]:
        """Cold authorization shared by browser and model history reads."""
        with self._connection(deadline_monotonic) as connection:
            return self.authorized_session(connection, session_id, memory_domain_id)

    def authorize_agent(self, *, root_session_id: str, agent_session_id: str,
                        memory_domain_id: str, deadline_monotonic: float):
        """Authorize the sidebar target without opening or retaining a Host."""
        with self._connection(deadline_monotonic) as connection:
            root = self.authorized_session(connection, root_session_id, memory_domain_id)
            agent = self.authorized_session(connection, agent_session_id, memory_domain_id)
            if root["root_session_id"] is not None or agent["root_session_id"] != root_session_id:
                raise KeyError(agent_session_id)
            return dict(agent)

    def queue_page(self, *, session_id: str, memory_domain_id: str,
                   root_session_id: str | None, after_sequence: int,
                   limit: int, deadline_monotonic: float,
                   delivery_mode: str = "NEW_TURN", target_turn_id: str | None = None):
        if type(after_sequence) is not int or after_sequence < 0 or not 1 <= limit <= MAXIMUM_CONTROL_ITEMS:
            raise ValueError("queue page boundary is invalid")
        if delivery_mode not in {"NEW_TURN", "STEER_ACTIVE_TURN"} or (
            delivery_mode == "NEW_TURN" and target_turn_id is not None
        ):
            raise ValueError("queue page delivery target is invalid")
        if delivery_mode == "STEER_ACTIVE_TURN":
            from pulsara_agent.identity import require_id
            require_id(target_turn_id, "turn")
        with self._connection(deadline_monotonic) as connection:
            session = self.authorized_session(connection, session_id, memory_domain_id)
            if root_session_id is not None:
                root = self.authorized_session(connection, root_session_id, memory_domain_id)
                if root["root_session_id"] is not None or session["root_session_id"] != root_session_id:
                    raise KeyError(session_id)
            rows = connection.execute(
                """SELECT * FROM pulsara_v3.prompt_queue_items
                   WHERE session_id=%s AND status='PENDING' AND delivery_mode=%s
                     AND (%s::text IS NULL OR target_turn_id=%s) AND queue_sequence>%s
                   ORDER BY queue_sequence LIMIT %s""",
                (session_id, delivery_mode, target_turn_id, target_turn_id, after_sequence, limit + 1),
            ).fetchall()
            selected, used = [], 0
            for row in rows[:limit]:
                item = self._queue_control(connection, row)
                size = item.ByteSize() + 8
                if used + size > MAXIMUM_SNAPSHOT_BYTES:
                    break
                selected.append(item)
                used += size
            if rows and not selected:
                raise CanonicalProtocolResourceExhausted("one queue item cannot fit its page byte bound")
            return (tuple(selected),
                    selected[-1].queue_sequence if len(rows) > len(selected) else None)

    def queue_item(self, *, session_id: str, memory_domain_id: str,
                   root_session_id: str | None, queue_item_id: str,
                   deadline_monotonic: float):
        with self._connection(deadline_monotonic) as connection:
            session = self.authorized_session(connection, session_id, memory_domain_id)
            if root_session_id is not None:
                root = self.authorized_session(connection, root_session_id, memory_domain_id)
                if root["root_session_id"] is not None or session["root_session_id"] != root_session_id:
                    raise KeyError(session_id)
            row = connection.execute(
                "SELECT * FROM pulsara_v3.prompt_queue_items WHERE session_id=%s AND id=%s",
                (session_id, queue_item_id),
            ).fetchone()
            return None if row is None else self._queue_control(connection, row)

    @staticmethod
    def _queue_control(connection, row):
        target = wire.PromptQueueControl(
            queue_item_id=str(row["id"]), queue_sequence=int(row["queue_sequence"]),
            status=str(row["status"]), input_origin=str(row["input_origin"]),
            delivery_mode=str(row["delivery_mode"]), target_turn_id=str(row["target_turn_id"] or ""),
            content=_content_reference(_owner_display_content(connection, row, queue=True)), command_id=str(row["command_id"] or ""),
            accepted_at_utc=_utc(row["accepted_at"]),
            source_session_id=str(row["source_session_id"] or ""),
            source_work_id=str(row["source_work_id"] or ""),
            source_turn_id=str(row["source_turn_id"] or ""),
            source_tool_attempt_id=str(row["source_tool_attempt_id"] or ""),
            source_cell_id=str(row["source_cell_id"] or ""),
            source_record_sequence=int(row["source_record_sequence"] or 0),
            cell_output_kind=str(row["cell_output_kind"] or ""),
            consumed_entry_id=str(row["consumed_entry_id"] or ""),
            waiting_on=[str(item["source_work_id"]) for item in row["work_inputs"]
                        if row["status"] == "PENDING" and item["kind"] == "dependency" and not item["ready"]],
        )
        if row["input_origin"] == "AGENT_INSTRUCTION" and row["work_title"] is not None:
            target.work_title = row["work_title"]
        if row["input_origin"] == "SCHEDULED_TASK":
            target.scheduled_input.CopyFrom(wire.ScheduledInputProvenance(
                task_id=str(row["scheduled_task_id"]), task_revision=int(row["scheduled_task_revision"]),
                due_at_utc=_utc(row["scheduled_due_at"]), trigger_source=row["scheduled_trigger_source"]))
        elif row["input_origin"] == "HUMAN_MESSAGE":
            target.requested_permission_mode = _permission_mode(str(row["requested_permission_mode"]))
        if row["permission_snapshot_id"] is not None:
            target.permission.CopyFrom(_permission_projection(row))
        return target

    @staticmethod
    def authorized_session(connection, session_id: str, memory_domain_id: str):
        row = connection.execute(
            """SELECT s.* FROM pulsara_v3.sessions s
               JOIN pulsara_v3.workspaces w ON w.id=s.workspace_id
                 AND w.memory_domain_id=s.memory_domain_id
               WHERE s.id=%s AND s.memory_domain_id=%s""",
            (session_id, memory_domain_id),
        ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return row

    @staticmethod
    def validate_history_cut(connection, session, cut_sequence: int, event_sequence_cut: int):
        if (type(cut_sequence) is not int or type(event_sequence_cut) is not int
            or cut_sequence < 0 or event_sequence_cut < 0):
            raise ValueError("history cut is invalid")
        if (int(session["latest_entry_sequence"]) < cut_sequence
            or int(session["latest_event_sequence"]) < event_sequence_cut):
            raise CanonicalProtocolGap("history cut is ahead of canonical head")
        mixed_cut = connection.execute(
            """SELECT 1 FROM pulsara_v3.transcript_entries e
               JOIN pulsara_v3.agent_events ev ON ev.session_id=e.session_id
                 AND ev.subject_entry_id=e.id
               WHERE e.session_id=%s AND e.entry_sequence<=%s
                 AND ev.event_sequence>%s LIMIT 1""",
            (session["id"], cut_sequence, event_sequence_cut),
        ).fetchone()
        if mixed_cut is not None:
            raise CanonicalProtocolGap("history entry and event cuts disagree")

    def history_page(
        self,
        *,
        session_id: str,
        cut_sequence: int,
        event_sequence_cut: int,
        before_entry_sequence: int,
        maximum_entries: int,
        deadline_monotonic: float,
        maximum_serialized_bytes: int = MAXIMUM_HISTORY_PAGE_BYTES,
        request_id: str = "",
    ) -> wire.HistoryPageResponse:
        _bounded(maximum_entries, MAXIMUM_SNAPSHOT_ENTRIES, "history entries")
        _bounded_bytes(
            maximum_serialized_bytes, MAXIMUM_HISTORY_PAGE_BYTES, "history page bytes"
        )
        if (
            cut_sequence < 0
            or event_sequence_cut < 0
            or before_entry_sequence < 1
            or before_entry_sequence > cut_sequence + 1
        ):
            raise ValueError("history cursor is invalid")
        with self._connection(deadline_monotonic) as connection:
            session = self._session(connection, session_id)
            self.validate_history_cut(connection, session, cut_sequence, event_sequence_cut)
            rows = connection.execute(
                """SELECT * FROM pulsara_v3.transcript_entries WHERE session_id=%s
                   AND entry_sequence<=%s AND entry_sequence<%s
                   ORDER BY entry_sequence DESC LIMIT %s""",
                (session_id, cut_sequence, before_entry_sequence, maximum_entries + 1),
            ).fetchall()
            frame = wire.ServerFrame(history_page=wire.HistoryPageResponse(request_id=request_id))
            response = frame.history_page
            if frame.ByteSize() > maximum_serialized_bytes:
                raise CanonicalProtocolResourceExhausted(
                    "history envelope cannot fit its byte bound"
                )
            relations = self._entry_relations(connection, rows[:maximum_entries])
            for row, entry in self._entry_candidates(connection, rows[:maximum_entries], relations):
                mounted = self._notices(
                    connection, session_id, event_sequence_cut, row, relations=relations,
                )
                previous_cursor = wire.HistoryCursor()
                had_cursor = response.HasField("older_history_cursor")
                if had_cursor:
                    previous_cursor.CopyFrom(response.older_history_cursor)
                previous_has_more = response.has_more
                previous_notices = len(response.interruption_notices)
                response.entries.add().CopyFrom(entry)
                response.interruption_notices.extend(mounted)
                response.has_more = len(response.entries) < len(rows)
                if response.has_more:
                    response.older_history_cursor.CopyFrom(
                        wire.HistoryCursor(
                            session_id=session_id,
                            cut_sequence=cut_sequence,
                            event_sequence_cut=event_sequence_cut,
                            entry_sequence=entry.entry_sequence,
                        )
                    )
                else:
                    response.ClearField("older_history_cursor")
                # Quote the full envelope, including cursor and all mounted notices.
                # Protobuf field order does not affect size; retain descending
                # entries while quoting the one frame, then reverse once.
                if frame.ByteSize() > maximum_serialized_bytes:
                    del response.entries[-1:]
                    del response.interruption_notices[previous_notices:]
                    response.has_more = previous_has_more
                    if had_cursor:
                        response.older_history_cursor.CopyFrom(previous_cursor)
                    else:
                        response.ClearField("older_history_cursor")
                    if not response.entries:
                        raise CanonicalProtocolResourceExhausted(
                            "one entry and its notices cannot fit history page"
                        )
                    break
            chronological = tuple(reversed(response.entries))
            response.ClearField("entries")
            response.entries.extend(chronological)
            return response

    def browser_history_window(
        self,
        *,
        session_id: str,
        memory_domain_id: str,
        deadline_monotonic: float,
        anchor_entry_id: str | None = None,
        cursor: Mapping[str, object] | None = None,
        maximum_entries: object = STAGE2_LIMITS.history_page_default_entries,
        maximum_serialized_bytes: object = MAXIMUM_HISTORY_PAGE_BYTES,
    ) -> dict[str, object]:
        """A disposable browser window, independent of all execution cursors.

        SQL owns keyset selection; the existing canonical converter owns entry
        identity/content. The only adaptation is a JSON envelope with two edges.
        The anchor is admitted first, so neighbours cannot displace the target.
        """
        with self._connection(deadline_monotonic) as connection:
            session = self.authorized_session(connection, session_id, memory_domain_id)
            maximum_entries = browser_history_uint64(maximum_entries, "history entries")
            maximum_serialized_bytes = browser_history_uint64(maximum_serialized_bytes, "history bytes")
            _bounded(maximum_entries, MAXIMUM_SNAPSHOT_ENTRIES, "history entries")
            _bounded_bytes(maximum_serialized_bytes, MAXIMUM_HISTORY_PAGE_BYTES, "history page bytes")
            if (anchor_entry_id is None) == (cursor is None):
                raise ValueError("exactly one history anchor or cursor is required")
            if anchor_entry_id is not None and (not isinstance(anchor_entry_id, str) or not anchor_entry_id):
                raise ValueError("history anchor must be an entry ID")
            if cursor is None:
                cut = int(session["latest_entry_sequence"])
                event_cut = int(session["latest_event_sequence"])
                direction = "anchor"
                anchor = connection.execute(
                    "SELECT * FROM pulsara_v3.transcript_entries WHERE session_id=%s AND id=%s",
                    (session_id, anchor_entry_id),
                ).fetchone()
                if anchor is None:
                    raise KeyError(anchor_entry_id)
                edge = int(anchor["entry_sequence"])
                before = connection.execute(
                    """SELECT * FROM pulsara_v3.transcript_entries
                       WHERE session_id=%s AND entry_sequence<%s
                       ORDER BY entry_sequence DESC LIMIT %s""",
                    (session_id, edge, maximum_entries - 1),
                ).fetchall()
                after = connection.execute(
                    """SELECT * FROM pulsara_v3.transcript_entries
                       WHERE session_id=%s AND entry_sequence>%s AND entry_sequence<=%s
                       ORDER BY entry_sequence LIMIT %s""",
                    (session_id, edge, cut, maximum_entries - 1),
                ).fetchall()
                candidates = [anchor]
                for index in range(max(len(before), len(after))):
                    if index < len(before):
                        candidates.append(before[index])
                    if index < len(after):
                        candidates.append(after[index])
                candidates = candidates[:maximum_entries]
            else:
                if cursor.get("session_id") != session_id:
                    raise ValueError("history cursor session conflicts")
                direction = cursor.get("direction")
                if direction not in {"older", "newer"}:
                    raise ValueError("history cursor direction is invalid")
                cut = browser_history_uint64(cursor.get("cut_sequence"), "history cut")
                event_cut = browser_history_uint64(cursor.get("event_sequence_cut"), "history event cut")
                edge = browser_history_uint64(cursor.get("entry_sequence"), "history edge")
                self._validate_browser_history_cut(connection, session, cut, event_cut)
                if not 1 <= edge <= cut:
                    raise ValueError("history edge is outside its cut")
                edge_row = connection.execute(
                    "SELECT id FROM pulsara_v3.transcript_entries WHERE session_id=%s AND entry_sequence=%s",
                    (session_id, edge),
                ).fetchone()
                if edge_row is None:
                    raise KeyError("history cursor edge")
                # These SQL fragments are a closed server-side enum, not input.
                comparison, order = ("<", "DESC") if direction == "older" else (">", "ASC")
                candidates = connection.execute(
                    f"""SELECT * FROM pulsara_v3.transcript_entries
                        WHERE session_id=%s AND entry_sequence {comparison} %s AND entry_sequence<=%s
                        ORDER BY entry_sequence {order} LIMIT %s""",
                    (session_id, edge, cut, maximum_entries),
                ).fetchall()
            bounds = connection.execute(
                """SELECT min(entry_sequence) AS first, max(entry_sequence) AS last
                   FROM pulsara_v3.transcript_entries WHERE session_id=%s AND entry_sequence<=%s""",
                (session_id, cut),
            ).fetchone()
            selected: list[Mapping[str, object]] = []
            entries: dict[str, dict[str, object]] = {}

            def envelope() -> dict[str, object]:
                ordered = sorted(selected, key=lambda row: int(row["entry_sequence"]))
                value: dict[str, object] = {
                    "session_id": session_id, "cut_sequence": str(cut),
                    "event_sequence_cut": str(event_cut), "direction": direction,
                    "entries": [entries[str(row["id"])] for row in ordered],
                    "coverage": _browser_coverage(ordered),
                }
                if anchor_entry_id is not None:
                    value["anchor_entry_id"] = anchor_entry_id
                for name, position, more in (
                    ("older", ordered[0] if ordered else None, bool(ordered and int(ordered[0]["entry_sequence"]) > bounds["first"])),
                    ("newer", ordered[-1] if ordered else None, bool(ordered and int(ordered[-1]["entry_sequence"]) < bounds["last"])),
                ):
                    if more:
                        value[name + "_cursor"] = {
                            "session_id": session_id, "cut_sequence": str(cut),
                            "event_sequence_cut": str(event_cut), "direction": name,
                            "entry_sequence": str(position["entry_sequence"]),
                        }
                return value

            response = envelope()
            if _browser_json_size(response) > maximum_serialized_bytes:
                raise CanonicalProtocolResourceExhausted("history window envelope cannot fit byte bound")
            relations = self._entry_relations(connection, candidates)
            entry_bytes = 0
            for row, entry in self._entry_candidates(connection, candidates, relations):
                projected = _browser_wire(entry)
                entries[str(row["id"])] = projected
                selected.append(row)
                candidate = envelope()
                # The standard encoder owns escaping and separators. Quote
                # each immutable entry once; only envelope/cursors/coverage
                # change as this window grows. Re-encoding all prior bodies
                # for every candidate otherwise makes byte admission quadratic.
                entry_bytes += _browser_json_size(projected)
                candidate_bytes = (
                    _browser_json_size({**candidate, "entries": []})
                    + entry_bytes + 2 * (len(selected) - 1)
                )
                if candidate_bytes > maximum_serialized_bytes:
                    selected.pop()
                    if not selected:
                        raise CanonicalProtocolResourceExhausted("history anchor or next entry cannot fit byte bound")
                    break
                response = candidate
            return response

    def browser_history_context(
        self,
        *,
        session_id: str,
        memory_domain_id: str,
        entry_ids: list[str],
        deadline_monotonic: float,
        boundary_event_ids: list[str] | None = None,
        cut_sequence: int | None = None,
        event_sequence_cut: int | None = None,
        maximum_serialized_bytes: object = MAXIMUM_HISTORY_PAGE_BYTES,
    ) -> dict[str, object]:
        """Enrich one bounded exact entry set, without reading transcript bodies.

        Initial/older/window pages and committed observation batches all call
        this same builder. Omitting both cuts asks for a fresh legal pair, not
        a synthetic maximum taken from a partial browser cache.
        """
        with self._connection(deadline_monotonic) as connection:
            session = self.authorized_session(connection, session_id, memory_domain_id)
            maximum_serialized_bytes = browser_history_uint64(maximum_serialized_bytes, "history bytes")
            if not isinstance(entry_ids, list) or any(not isinstance(item, str) or not item for item in entry_ids):
                raise ValueError("history context entry IDs must be strings")
            if boundary_event_ids is None:
                boundary_event_ids = []
            if not isinstance(boundary_event_ids, list) or any(not isinstance(item, str) or not item for item in boundary_event_ids):
                raise ValueError("history context boundary event IDs must be strings")
            if len(entry_ids) + len(boundary_event_ids) > MAXIMUM_SNAPSHOT_ENTRIES:
                raise ValueError("history context exceeds the Protocol v3 entry bound")
            if len(set(entry_ids)) != len(entry_ids):
                raise ValueError("history context entry IDs must be unique")
            if len(set(boundary_event_ids)) != len(boundary_event_ids):
                raise ValueError("history context boundary event IDs must be unique")
            if (cut_sequence is None) != (event_sequence_cut is None):
                raise ValueError("history context requires both cuts or neither")
            _bounded_bytes(maximum_serialized_bytes, MAXIMUM_HISTORY_PAGE_BYTES, "history context bytes")
            if cut_sequence is None:
                cut_sequence = int(session["latest_entry_sequence"])
                event_sequence_cut = int(session["latest_event_sequence"])
            else:
                self._validate_browser_history_cut(connection, session, cut_sequence, event_sequence_cut)
            rows = connection.execute(
                """SELECT id, entry_sequence, entry_owner_kind, turn_id, imported_history_group_id
                   FROM pulsara_v3.transcript_entries WHERE session_id=%s AND id=ANY(%s)
                   ORDER BY entry_sequence""",
                (session_id, entry_ids),
            ).fetchall()
            if len(rows) != len(entry_ids):
                raise KeyError("history context entry does not belong to session")
            if any(int(row["entry_sequence"]) > cut_sequence for row in rows):
                raise CanonicalProtocolGap("history context target is beyond its cut")
            response: dict[str, object] = {
                "session_id": session_id, "cut_sequence": str(cut_sequence),
                "event_sequence_cut": str(event_sequence_cut),
                "entry_ids": [str(row["id"]) for row in rows],
                "coverage": _browser_coverage(rows), "groups": [], "entry_contexts": [],
                "interruption_notices": [], "compactions": [],
                "boundary_entries": [],
            }
            encoded_bytes = _browser_json_size(response)
            measured_lengths = {name: 0 for name in (
                "groups", "entry_contexts", "interruption_notices", "compactions",
                "boundary_entries",
            )}

            def check_budget() -> None:
                nonlocal encoded_bytes
                # Sections only append complete values. Charge each item once,
                # including JSON's comma-space, rather than re-encoding a long
                # occurrence list quadratically before reporting its bound.
                for name, measured in measured_lengths.items():
                    values = response[name]
                    for index in range(measured, len(values)):
                        encoded_bytes += _browser_json_size(values[index]) + (2 if index else 0)
                    measured_lengths[name] = len(values)
                if encoded_bytes > maximum_serialized_bytes:
                    raise CanonicalProtocolResourceExhausted("necessary history context cannot fit byte bound")

            check_budget()
            self._browser_context_boundary_entries(
                connection, session_id, event_sequence_cut, boundary_event_ids, response, check_budget,
            )
            if not rows:
                return response
            rows = self._browser_context_entry_rows(
                connection, session_id, entry_ids, cut_sequence, event_sequence_cut,
            )
            self._browser_context_groups(connection, session_id, cut_sequence, event_sequence_cut, rows, response, check_budget)
            sequences = tuple(int(row["entry_sequence"]) for row in rows)
            response["interruption_notices"] = [
                _browser_wire(self._notice_wire(notice)) for notice in (
                    *read_executed_notices(connection, session_id=session_id, event_cut=event_sequence_cut,
                                           entry_sequences=sequences),
                    *read_imported_notices(connection, session_id=session_id, entry_sequences=sequences),
                )
            ]
            check_budget()
            # An edge is the highest ROOT sequence mounted before an adoption
            # exactly when its first acceptance is earlier, and no higher
            # sequence has an earlier acceptance. Do not assume acceptance
            # order or uniqueness. The descending running MIN describes those
            # higher sequences without PostgreSQL reaggregating each suffix.
            # Scan metadata from the page's first ROOT edge, not entry bodies;
            # old/sparse pages may still need the remaining session suffix.
            # Repeated adoptions may share one edge. Stream the occurrences
            # with the original per-item byte check and error order.
            with connection.cursor(name="browser_history_compactions") as events:
                events.itersize = MAXIMUM_SNAPSHOT_ENTRIES
                events.execute(
                    """WITH requested_edges AS MATERIALIZED (
                         SELECT entry_sequence FROM pulsara_v3.transcript_entries
                         WHERE session_id=%s AND id=ANY(%s) AND entry_owner_kind='EXECUTED_TURN'
                       ), first_acceptances AS (
                         SELECT e.entry_sequence, min(prior.event_sequence) AS first_accepted
                         FROM pulsara_v3.transcript_entries e JOIN pulsara_v3.agent_events prior
                           ON prior.session_id=e.session_id AND prior.subject_entry_id=e.id
                         WHERE e.session_id=%s AND e.entry_owner_kind='EXECUTED_TURN' AND prior.event_sequence<=%s
                           AND e.entry_sequence >= (SELECT min(entry_sequence) FROM requested_edges)
                         GROUP BY e.entry_sequence
                       ), edge_bounds AS (
                         SELECT entry_sequence, first_accepted,
                           min(first_accepted) OVER (ORDER BY entry_sequence DESC
                             ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS next_accepted
                         FROM first_acceptances
                       ), intervals AS (
                         SELECT b.entry_sequence, b.first_accepted, b.next_accepted
                         FROM edge_bounds b JOIN requested_edges USING (entry_sequence)
                         UNION ALL
                         SELECT 0::bigint, 0::bigint, (
                           SELECT min(prior.event_sequence) FROM pulsara_v3.agent_events prior
                           JOIN pulsara_v3.transcript_entries e
                             ON e.session_id=prior.session_id AND e.id=prior.subject_entry_id
                           WHERE e.session_id=%s AND e.entry_owner_kind='EXECUTED_TURN'
                         ) WHERE EXISTS (
                           SELECT 1 FROM pulsara_v3.transcript_entries first_entry
                           WHERE first_entry.session_id=%s AND first_entry.id=ANY(%s)
                             AND NOT EXISTS (SELECT 1 FROM pulsara_v3.transcript_entries earlier
                               WHERE earlier.session_id=first_entry.session_id
                                 AND earlier.entry_sequence<first_entry.entry_sequence)
                         )
                       )
                       SELECT ev.event_id, ev.event_sequence, ev.accepted_at,
                              r.turn_id, r.id AS context_binding_revision_id, r.source_through_sequence,
                              edge.entry_sequence AS adopted_after_entry_sequence
                       FROM intervals edge JOIN pulsara_v3.agent_events ev
                         ON ev.event_sequence>edge.first_accepted
                           AND (edge.next_accepted IS NULL OR ev.event_sequence<=edge.next_accepted)
                       JOIN pulsara_v3.turn_context_binding_revisions r
                         ON r.session_id=ev.session_id AND r.id=ev.subject_context_binding_revision_id
                       JOIN pulsara_v3.turns t ON t.session_id=r.session_id AND t.id=r.turn_id
                       WHERE ev.session_id=%s AND ev.event_type='CompactionAdopted'
                         AND ev.event_sequence<=%s
                       ORDER BY ev.event_sequence""",
                    (session_id, entry_ids, session_id, event_sequence_cut,
                     session_id, session_id, entry_ids, session_id, event_sequence_cut),
                )
                for event in events:
                    response["compactions"].append({
                        "event_id": str(event["event_id"]), "event_sequence": str(event["event_sequence"]),
                        "turn_id": str(event["turn_id"]), "context_binding_revision_id": str(event["context_binding_revision_id"]),
                        "source_through_sequence": str(event["source_through_sequence"]),
                        "adopted_after_entry_sequence": str(event["adopted_after_entry_sequence"]),
                        "accepted_at_utc": _utc(event["accepted_at"]),
                    })
                    check_budget()
            return response

    @staticmethod
    def _browser_context_boundary_entries(connection, session_id, event_cut, event_ids, response, check_budget):
        if not event_ids:
            return
        # Exact committed occurrence IDs locate the page to invalidate. Current
        # coalesced control (in particular its latest adoption) is not evidence
        # that an earlier occurrence has been observed or its page refreshed.
        events = connection.execute(
            """SELECT ev.event_id, ev.event_sequence, ev.event_type,
                      t.id AS owner_turn_id,
                      mount.id AS entry_id, mount.entry_sequence
               FROM pulsara_v3.agent_events ev
               LEFT JOIN pulsara_v3.turn_context_binding_revisions r
                 ON r.session_id=ev.session_id AND r.id=ev.subject_context_binding_revision_id
               LEFT JOIN pulsara_v3.turns t ON t.session_id=ev.session_id
                 AND t.id=coalesce(ev.subject_turn_id, r.turn_id)
               LEFT JOIN LATERAL (
                 SELECT e.id, e.entry_sequence FROM pulsara_v3.transcript_entries e
                 JOIN pulsara_v3.agent_events accepted
                   ON accepted.session_id=e.session_id AND accepted.subject_entry_id=e.id
                 WHERE e.session_id=ev.session_id AND e.entry_owner_kind='EXECUTED_TURN'
                   AND accepted.event_sequence<ev.event_sequence
                   AND ((ev.event_type='TurnInterrupted' AND e.turn_id=t.id)
                     OR ev.event_type='CompactionAdopted')
                 ORDER BY e.entry_sequence DESC LIMIT 1
               ) mount ON true
               WHERE ev.session_id=%s AND ev.event_id=ANY(%s)
               ORDER BY ev.event_sequence""", (session_id, event_ids),
        ).fetchall()
        if len(events) != len(event_ids):
            raise KeyError("history boundary occurrence does not belong to session")
        for event in events:
            if int(event["event_sequence"]) > event_cut:
                raise CanonicalProtocolGap("history boundary occurrence is beyond its cut")
            if event["event_type"] not in {"CompactionAdopted", "TurnInterrupted"}:
                raise ValueError("history boundary target is not a boundary occurrence")
            if event["owner_turn_id"] is None or event["entry_id"] is None:
                raise ValueError("history boundary occurrence has no canonical owner mount")
            response["boundary_entries"].append({
                "event_id": str(event["event_id"]), "event_sequence": str(event["event_sequence"]),
                "entry_id": str(event["entry_id"]), "entry_sequence": str(event["entry_sequence"]),
            })
            check_budget()

    def _validate_browser_history_cut(self, connection, session, cut, event_cut):
        self.validate_history_cut(connection, session, cut, event_cut)
        # A legal pair describes the full entry head at that event cut. Imported
        # entries are present at genesis and have no entry-acceptance occurrence.
        # Do not accept a browser's arbitrary partial-cache maximum as a cut.
        head = connection.execute(
            """SELECT coalesce(max(e.entry_sequence), 0) AS head
               FROM pulsara_v3.transcript_entries e WHERE e.session_id=%s
                 AND (e.entry_owner_kind='IMPORTED_HISTORY' OR EXISTS (
                   SELECT 1 FROM pulsara_v3.agent_events ev
                   WHERE ev.session_id=e.session_id AND ev.subject_entry_id=e.id
                     AND ev.event_sequence<=%s))""", (session["id"], event_cut),
        ).fetchone()
        if int(head["head"]) != cut:
            raise CanonicalProtocolGap("history entry and event cuts are not a paired head")

    @staticmethod
    def _browser_context_entry_rows(connection, session_id, entry_ids, cut_sequence, event_sequence_cut):
        # The exact set and envelope were authorized and bounded first. Read
        # each entry's neighbours and executed segment in one SQL operation;
        # all lookups retain the same session, owner and canonical cuts.
        # A boundary's maximum mounted sequence is below an entry exactly
        # when no same-owner entry at or after it was accepted before that
        # boundary. Running MIN keeps that metadata test independent of the
        # number/order of acceptance occurrences. Reuse selected owners' scalar
        # entry metadata for limits, mounts and starts, including sequences
        # beyond the entry cut; only segment starts apply that cut. Mount each
        # page-selected (owner, event) pair once, so an exact tail entry does not
        # force mounts for every older owner adoption. No bodies enter the CTEs.
        return connection.execute(
            """WITH requested AS MATERIALIZED (
                 SELECT id, entry_sequence, entry_owner_kind, turn_id, imported_history_group_id
                 FROM pulsara_v3.transcript_entries WHERE session_id=%s AND id=ANY(%s)
               ), segment_owners AS MATERIALIZED (
                 SELECT owner.turn_id
                 FROM (SELECT DISTINCT turn_id FROM requested WHERE entry_owner_kind='EXECUTED_TURN') owner
                 CROSS JOIN LATERAL (
                   SELECT ev.event_id FROM pulsara_v3.agent_events ev
                   LEFT JOIN pulsara_v3.turn_context_binding_revisions r
                     ON r.session_id=ev.session_id AND r.id=ev.subject_context_binding_revision_id
                   WHERE ev.session_id=%s AND ev.event_sequence<=%s
                     AND ev.event_type IN ('CompactionAdopted', 'TurnInterrupted')
                     AND CASE WHEN ev.event_type='CompactionAdopted' THEN r.turn_id ELSE ev.subject_turn_id END=owner.turn_id
                   ORDER BY ev.event_sequence DESC LIMIT 1
                 ) present
               ), owner_floors AS (
                 SELECT turn_id, min(entry_sequence) AS first_sequence FROM requested
                 WHERE entry_owner_kind='EXECUTED_TURN' AND turn_id IN (SELECT turn_id FROM segment_owners)
                 GROUP BY turn_id
               ), acceptances AS (
                 SELECT subject_entry_id, min(event_sequence) AS first_accepted
                 FROM pulsara_v3.agent_events
                 WHERE session_id=%s AND event_sequence<=%s AND subject_entry_id IS NOT NULL
                 GROUP BY subject_entry_id
               ), owner_first_acceptances AS MATERIALIZED (
                 SELECT entry.id, entry.turn_id, entry.entry_sequence, accepted.first_accepted
                 FROM segment_owners owner JOIN pulsara_v3.transcript_entries entry
                   ON entry.session_id=%s AND entry.turn_id=owner.turn_id
                 LEFT JOIN acceptances accepted ON accepted.subject_entry_id=entry.id
               ), owner_limits AS (
                 SELECT entry.turn_id, entry.entry_sequence,
                   min(entry.first_accepted) OVER (PARTITION BY entry.turn_id ORDER BY entry.entry_sequence DESC
                     ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS event_upper
                 FROM owner_first_acceptances entry JOIN owner_floors floor ON floor.turn_id=entry.turn_id
                 WHERE entry.entry_sequence>=floor.first_sequence
               ), selected_segments AS MATERIALIZED (
                 SELECT e.id AS entry_id, e.turn_id, segment.event_id, segment.event_sequence
                 FROM requested e LEFT JOIN owner_limits owner_limit
                   ON owner_limit.turn_id=e.turn_id AND owner_limit.entry_sequence=e.entry_sequence
                 CROSS JOIN LATERAL (
                   SELECT ev.event_id, ev.event_sequence FROM pulsara_v3.agent_events ev
                   LEFT JOIN pulsara_v3.turn_context_binding_revisions r
                     ON r.session_id=ev.session_id AND r.id=ev.subject_context_binding_revision_id
                   WHERE ev.session_id=%s AND ev.event_sequence<=%s
                     AND (owner_limit.event_upper IS NULL OR ev.event_sequence<=owner_limit.event_upper)
                     AND ev.event_type IN ('CompactionAdopted', 'TurnInterrupted')
                     AND CASE WHEN ev.event_type='CompactionAdopted' THEN r.turn_id ELSE ev.subject_turn_id END=e.turn_id
                     AND e.entry_owner_kind='EXECUTED_TURN' AND e.turn_id IN (SELECT turn_id FROM segment_owners)
                   ORDER BY ev.event_sequence DESC LIMIT 1
                 ) segment
               ), segment_mounts AS MATERIALIZED (
                 SELECT segment.event_id, segment.turn_id, first_entry.id AS segment_start_id
                 FROM (SELECT DISTINCT event_id, event_sequence, turn_id FROM selected_segments) segment
                 LEFT JOIN LATERAL (
                   SELECT max(mounted.entry_sequence) AS entry_sequence
                   FROM owner_first_acceptances mounted
                   WHERE mounted.first_accepted<segment.event_sequence AND mounted.turn_id=segment.turn_id
                 ) mount ON true
                 LEFT JOIN LATERAL (
                   SELECT first_entry.id FROM owner_first_acceptances first_entry
                   WHERE first_entry.turn_id=segment.turn_id
                     AND first_entry.entry_sequence>coalesce(mount.entry_sequence,0) AND first_entry.entry_sequence<=%s
                   ORDER BY first_entry.entry_sequence LIMIT 1
                 ) first_entry ON true
               )
               SELECT e.id, e.entry_sequence, e.entry_owner_kind, e.turn_id, e.imported_history_group_id,
                      previous_entry.id AS previous_id, next_entry.id AS next_id,
                      segment.event_id AS segment_event_id, mount.segment_start_id AS segment_start_id
               FROM requested e
               LEFT JOIN selected_segments segment ON segment.entry_id=e.id
               LEFT JOIN segment_mounts mount ON mount.event_id=segment.event_id AND mount.turn_id=e.turn_id
               LEFT JOIN LATERAL (
                 SELECT neighbour.id FROM pulsara_v3.transcript_entries neighbour
                 WHERE neighbour.session_id=%s AND neighbour.entry_sequence<e.entry_sequence
                   AND ((e.entry_owner_kind='EXECUTED_TURN' AND neighbour.turn_id=e.turn_id)
                     OR (e.entry_owner_kind='IMPORTED_HISTORY' AND neighbour.imported_history_group_id=e.imported_history_group_id))
                 ORDER BY neighbour.entry_sequence DESC LIMIT 1
               ) previous_entry ON true
               LEFT JOIN LATERAL (
                 SELECT neighbour.id FROM pulsara_v3.transcript_entries neighbour
                 WHERE neighbour.session_id=%s AND neighbour.entry_sequence>e.entry_sequence
                   AND neighbour.entry_sequence<=%s
                   AND ((e.entry_owner_kind='EXECUTED_TURN' AND neighbour.turn_id=e.turn_id)
                     OR (e.entry_owner_kind='IMPORTED_HISTORY' AND neighbour.imported_history_group_id=e.imported_history_group_id))
                 ORDER BY neighbour.entry_sequence LIMIT 1
               ) next_entry ON true
               ORDER BY e.entry_sequence""",
            (session_id, entry_ids, session_id, event_sequence_cut, session_id, event_sequence_cut,
             session_id, session_id, event_sequence_cut, cut_sequence,
             session_id, session_id, cut_sequence),
        ).fetchall()

    def _browser_context_groups(self, connection, session_id, cut, event_cut, rows, response, check_budget):
        session_scope = _session_scope(connection, session_id)
        groups: dict[tuple[str, str], dict[str, object]] = {}
        imported_interruptions: dict[str, int] = {}
        imported_segment_starts: dict[str, str] = {}
        owner_keys = {
            (str(row["entry_owner_kind"]), str(row["turn_id"] if row["entry_owner_kind"] == "EXECUTED_TURN" else row["imported_history_group_id"]))
            for row in rows
        }
        boundaries = self._browser_context_group_rows(connection, session_id, cut, owner_keys)

        def group(kind: str, owner_id: str) -> dict[str, object]:
            key = (kind, owner_id)
            if key in groups:
                return groups[key]
            boundary = boundaries.get(key)
            if boundary is None:
                raise KeyError("history context owner has no entry at cut")
            value: dict[str, object] = {
                "owner_kind": kind, "owner_id": owner_id,
                "scope_kind": session_scope,
                "initial_entry_id": str(boundary["initial_entry_id"]),
                "first_entry_sequence": str(boundary["first_sequence"]),
                "last_entry_sequence": str(boundary["last_sequence"]),
            }
            if boundary["final_entry_id"]:
                value["final_entry_id"] = str(boundary["final_entry_id"])
            if boundary["interruption_present"]:
                # Stored objects can be malformed. Preserve the original
                # driver/Python errors only when this group is reached, after
                # earlier complete groups have passed their byte check. Its
                # unbounded diagnostics must not enter the batch rowset.
                outcome = connection.execute(
                    """SELECT interruption_outcome FROM pulsara_v3.imported_history_groups
                       WHERE session_id=%s AND id=%s""", (session_id, owner_id),
                ).fetchone()["interruption_outcome"]
                imported_interruptions[owner_id] = int(outcome["display_after_entry_sequence"])
            # Ordering belongs to the session being read, independently of
            # whether its scope is ROOT or SUBAGENT.
            for direction in ("previous", "next"):
                neighbour = boundary[direction + "_owner_id"]
                if neighbour:
                    value[direction + "_owner_id"] = str(neighbour)
            groups[key] = value
            response["groups"].append(value)
            check_budget()
            return value

        segment_facts: dict[str, tuple[str, ...]] = {}
        for row in rows:
            kind = str(row["entry_owner_kind"])
            owner_id = str(row["turn_id"] if kind == "EXECUTED_TURN" else row["imported_history_group_id"])
            segment_fact = ("history-initial", kind, owner_id)
            owner = group(kind, owner_id)
            context: dict[str, object] = {
                "entry_id": str(row["id"]), "owner_kind": kind, "owner_id": owner_id,
                "segment_id": derive_id("segment", "history-initial", kind, owner_id),
                "segment_start_entry_id": owner["initial_entry_id"],
            }
            if row["previous_id"]:
                context["previous_entry_id"] = str(row["previous_id"])
            if row["next_id"]:
                context["next_entry_id"] = str(row["next_id"])
            if kind == "EXECUTED_TURN":
                if row["segment_event_id"]:
                    segment_fact = ("history-boundary", kind, owner_id, str(row["segment_event_id"]))
                    context["segment_id"] = derive_id("segment", *segment_fact)
                    context["segment_start_entry_id"] = str(row["segment_start_id"])
            elif owner_id in imported_interruptions and int(row["entry_sequence"]) > imported_interruptions[owner_id]:
                if owner_id not in imported_segment_starts:
                    first = connection.execute(
                        """SELECT id FROM pulsara_v3.transcript_entries WHERE session_id=%s AND imported_history_group_id=%s
                           AND entry_sequence>%s AND entry_sequence<=%s ORDER BY entry_sequence LIMIT 1""",
                        (session_id, owner_id, imported_interruptions[owner_id], cut),
                    ).fetchone()
                    imported_segment_starts[owner_id] = str(first["id"])
                segment_fact = ("history-interruption", kind, owner_id)
                context["segment_id"] = derive_id("segment", *segment_fact)
                context["segment_start_entry_id"] = imported_segment_starts[owner_id]
            segment_id = str(context["segment_id"])
            prior_fact = segment_facts.setdefault(segment_id, segment_fact)
            if prior_fact != segment_fact:
                raise ConversationKernelConflict("history segment identity collision")
            response["entry_contexts"].append(context)
            check_budget()

    @staticmethod
    def _browser_context_group_rows(connection, session_id, cut, owner_keys):
        # Only owners reachable from the already authorized exact entry set
        # enter Python. PostgreSQL owns session ordering and bounded neighbour reads.
        owner_queries = []
        parameters = [session_id, cut, session_id, cut]
        for kind, owner_table, owner_column, interruption_fields in (
            ("EXECUTED_TURN", "turns", "turn_id",
             "false AS interruption_present"),
            ("IMPORTED_HISTORY", "imported_history_groups", "imported_history_group_id",
             "owner.interruption_outcome IS NOT NULL AND owner.interruption_outcome<>'{}'::jsonb AS interruption_present"),
        ):
            owner_queries.append(f"""SELECT '{kind}' AS owner_kind, owner.id AS owner_id,
                      first_entry.id AS initial_entry_id, first_entry.entry_sequence AS first_sequence,
                      last_entry.entry_sequence AS last_sequence, owner.final_entry_id,
                      {interruption_fields}
               FROM pulsara_v3.{owner_table} owner
               JOIN LATERAL (SELECT * FROM pulsara_v3.transcript_entries e
                 WHERE e.session_id=owner.session_id AND e.{owner_column}=owner.id AND e.entry_sequence<=%s
                 ORDER BY e.entry_sequence LIMIT 1) first_entry ON true
               JOIN LATERAL (SELECT e.entry_sequence FROM pulsara_v3.transcript_entries e
                 WHERE e.session_id=owner.session_id AND e.{owner_column}=owner.id AND e.entry_sequence<=%s
                 ORDER BY e.entry_sequence DESC LIMIT 1) last_entry ON true
               WHERE owner.session_id=%s AND owner.id=ANY(%s)""")
            parameters.extend((cut, cut, session_id, [owner for owner_kind, owner in owner_keys if owner_kind == kind]))
        result = connection.execute(
            """WITH owners AS (
                 SELECT t.id AS owner_id, first_entry.entry_sequence FROM pulsara_v3.turns t
                 JOIN LATERAL (SELECT e.entry_sequence FROM pulsara_v3.transcript_entries e
                   WHERE e.session_id=t.session_id AND e.turn_id=t.id AND e.entry_owner_kind='EXECUTED_TURN'
                   ORDER BY e.entry_sequence LIMIT 1) first_entry ON true
                 WHERE t.session_id=%s AND first_entry.entry_sequence<=%s
                 UNION ALL
                 SELECT g.id AS owner_id, first_entry.entry_sequence FROM pulsara_v3.imported_history_groups g
                 JOIN LATERAL (SELECT e.entry_sequence FROM pulsara_v3.transcript_entries e
                   WHERE e.session_id=g.session_id AND e.imported_history_group_id=g.id
                   ORDER BY e.entry_sequence LIMIT 1) first_entry ON true
                 WHERE g.session_id=%s AND first_entry.entry_sequence<=%s), boundaries AS ("""
            + " UNION ALL ".join(owner_queries) + """)
               SELECT boundary.*, previous.owner_id AS previous_owner_id,
                      next.owner_id AS next_owner_id
               FROM boundaries boundary
               LEFT JOIN LATERAL (
                 SELECT owner_id FROM owners WHERE entry_sequence<boundary.first_sequence ORDER BY entry_sequence DESC LIMIT 1
               ) previous ON true
               LEFT JOIN LATERAL (
                 SELECT owner_id FROM owners WHERE entry_sequence>boundary.first_sequence ORDER BY entry_sequence LIMIT 1
               ) next ON true""",
            parameters,
        ).fetchall()
        return {(str(item["owner_kind"]), str(item["owner_id"])): item for item in result}



    @staticmethod
    def _snapshot_value(
        *,
        session: Mapping[str, object],
        session_id: str,
        cut: int,
        entries: tuple[wire.CanonicalEntry, ...],
        control: wire.CanonicalControl,
        has_older: bool,
        notices: tuple[wire.TurnInterruptionNotice, ...],
    ) -> wire.CanonicalSessionSnapshot:
        snapshot = wire.CanonicalSessionSnapshot(
            session_id=session_id,
            workspace_id=str(session["workspace_id"]),
            writer_generation=int(session["writer_generation"]),
            entry_sequence_cut=cut,
            event_sequence_cut=int(session["latest_event_sequence"]),
            entries=entries,
            control=control,
            interruption_notices=notices,
        )
        if has_older:
            snapshot.older_history_cursor.CopyFrom(
                wire.HistoryCursor(
                    session_id=session_id,
                    cut_sequence=cut,
                    event_sequence_cut=int(session["latest_event_sequence"]),
                    entry_sequence=(entries[0].entry_sequence if entries else cut + 1),
                )
            )
        return snapshot

    def observe_committed(
        self,
        *,
        session_id: str,
        after_event_sequence: int,
        maximum_events: int,
        maximum_bytes: int,
        deadline_monotonic: float,
    ) -> CanonicalObservationBatch:
        _bounded(maximum_events, MAXIMUM_OBSERVATION_EVENTS, "observation events")
        _bounded(maximum_bytes, MAXIMUM_OBSERVATION_BYTES, "observation bytes")
        if after_event_sequence < 0:
            raise ValueError("event cursor must be non-negative")
        with self._connection(deadline_monotonic) as connection:
            session = self._session(connection, session_id)
            high_water = int(session["latest_event_sequence"])
            if after_event_sequence > high_water:
                return CanonicalObservationBatch(
                    through_event_sequence=high_water,
                    projections=(),
                    gap_reason="CLIENT_CURSOR_AHEAD",
                )
            # The event query cannot produce rows beyond this transaction cut.
            if after_event_sequence == high_water:
                return CanonicalObservationBatch(through_event_sequence=high_water, projections=())
            events = connection.execute(
                """
                SELECT * FROM pulsara_v3.agent_events
                WHERE session_id = %s
                  AND event_sequence > %s AND event_sequence <= %s
                ORDER BY event_sequence LIMIT %s
                """,
                (session_id, after_event_sequence, high_water, maximum_events + 1),
            ).fetchall()
            control: wire.CanonicalControl | None = None
            result: list[wire.CommittedObservationProjection] = []
            total = 0
            through = after_event_sequence
            for event in events[:maximum_events]:
                event_type = str(event["event_type"])
                if event_type not in _COMMITTED_ENUM:
                    return CanonicalObservationBatch(
                        through_event_sequence=high_water,
                        projections=(),
                        gap_reason="COMMITTED_SCHEMA_INCOMPATIBLE",
                    )
                subject_slot, subject_id = _event_subject(event)
                projection = wire.CommittedObservationProjection(
                    event_sequence=int(event["event_sequence"]),
                    event_id=str(event["event_id"]),
                    event_type=_COMMITTED_ENUM[event_type],
                    subject_slot=subject_slot,
                    subject_id=subject_id,
                )
                if event_type in _ENTRY_TYPES:
                    row = connection.execute(
                        """SELECT * FROM pulsara_v3.transcript_entries
                           WHERE session_id = %s AND id = %s""",
                        (session_id, subject_id),
                    ).fetchone()
                    if row is None:
                        raise RuntimeError("committed entry subject is missing")
                    projection.projection_kind = wire.IMMUTABLE_ENTRY
                    projection.entry.CopyFrom(self._entry(connection, row))
                elif event_type in _CONTROL_TYPES:
                    if control is None:
                        projection.projection_kind = wire.CURRENT_CONTROL
                        projection.control_read_event_sequence = high_water
                        control = self._control(
                            connection,
                            session_id=session_id,
                            lifecycle=str(session["lifecycle"]),
                            maximum_items=MAXIMUM_CONTROL_ITEMS,
                            maximum_serialized_bytes=max(0, maximum_bytes - total - projection.ByteSize() - 8),
                            entry_sequence_floor=max(
                                1,
                                int(session["latest_entry_sequence"])
                                - MAXIMUM_SNAPSHOT_ENTRIES
                                + 1,
                            ),
                        )
                        projection.current_control.CopyFrom(control)
                    else:
                        # The event remains ordered and visible; only its
                        # duplicate derived snapshot is coalesced in this batch.
                        projection.projection_kind = wire.CURRENT_CONTROL
                if event_type == CommittedEventType.TURN_INTERRUPTED.value:
                    facts = read_executed_notices(
                        connection,
                        session_id=session_id,
                        event_cut=int(event["event_sequence"]),
                        turn_id=subject_id,
                    )
                    if facts:
                        if len(facts) != 1:
                            raise RuntimeError("interruption occurrence is not unique")
                        projection.interruption_notice.CopyFrom(
                            self._notice_wire(facts[0])
                        )
                total += len(projection.SerializeToString(deterministic=True))
                if total > maximum_bytes:
                    if not result:
                        return CanonicalObservationBatch(
                            through_event_sequence=after_event_sequence,
                            projections=(),
                            gap_reason="COMMITTED_EVENT_TOO_LARGE",
                        )
                    break
                result.append(projection)
                through = int(event["event_sequence"])
            return CanonicalObservationBatch(through, tuple(result))

    def resolve_content_reference(
        self,
        *,
        session_id: str,
        deadline_monotonic: float,
        entry_id: str | None = None,
        queue_item_id: str | None = None,
        block_id: str | None = None,
        image_ref_ordinal: int | None = None,
        visualization_ordinal: int | None = None,
        reasoning_ordinal: int | None = None,
        image_ref: str | None = None,
    ) -> Mapping[str, object]:
        """Re-authorize an exact entry/block content edge before blob hydration."""
        if sum(value is not None for value in (entry_id, queue_item_id, image_ref)) != 1:
            raise ValueError("exactly one content target is required")
        if image_ref is not None and any(value is not None for value in (block_id, image_ref_ordinal, visualization_ordinal)):
            raise ValueError("image reference content target is invalid")
        if image_ref_ordinal is not None and (
            isinstance(image_ref_ordinal, bool) or image_ref_ordinal < 0
        ):
            raise ValueError("prompt image ordinal is invalid")
        if queue_item_id is not None and block_id is not None:
            raise ValueError("queue content has no block target")
        if image_ref_ordinal is not None and block_id is not None:
            raise ValueError("prompt image content has no block target")
        if visualization_ordinal is not None and (
            isinstance(visualization_ordinal, bool)
            or visualization_ordinal < 0
            or entry_id is None
            or block_id is not None
            or image_ref_ordinal is not None
        ):
            raise ValueError("visualization content target is invalid")
        if reasoning_ordinal is not None and (
            isinstance(reasoning_ordinal, bool) or not isinstance(reasoning_ordinal, int)
            or reasoning_ordinal < 0 or entry_id is None
            or not is_valid_id(block_id, "reasoning-block")
            or image_ref_ordinal is not None or visualization_ordinal is not None
        ):
            raise ValueError("reasoning content target is invalid")
        if is_valid_id(block_id, "reasoning-block") and reasoning_ordinal is None:
            raise ValueError("reasoning ordinal is required")
        with self._connection(deadline_monotonic) as connection:
            self._session(connection, session_id)
            if reasoning_ordinal is not None:
                derived = self._resolve_reasoning_content(
                    connection, session_id=session_id, entry_id=entry_id,
                    block_id=block_id, ordinal=reasoning_ordinal)
                if derived is None:
                    raise KeyError(block_id)
                return derived
            if image_ref is not None:
                from pulsara_agent.conversation_kernel.prompt_storage import read_image_reference_in_connection
                from pulsara_agent.conversation_kernel.prompt_content import MAXIMUM_PROMPT_MULTIPART_BYTES
                image = read_image_reference_in_connection(
                    connection, image_ref=image_ref, maximum_encoded_bytes=MAXIMUM_PROMPT_MULTIPART_BYTES,
                )
                return {"validated_image": image, "inline_content": None,
                        "blob_id": image.image_ref, "content_digest": "sha256:" + sha256(image.immutable_bytes).hexdigest(),
                        "content_size": len(image.immutable_bytes), "content_media_type": image.media_type,
                        "content_codec": "binary", "image_ref": image.image_ref, "width": image.width, "height": image.height}
            if visualization_ordinal is not None:
                from pulsara_agent.conversation_kernel.visualization import saved_visualizations
                items = saved_visualizations(connection, session_id, entry_id)
                if visualization_ordinal >= len(items) or items[visualization_ordinal]["state"] != "READY":
                    raise KeyError(entry_id)
                facts = items[visualization_ordinal]
                row = connection.execute(
                    """SELECT session_id, workspace_id, NULL::bytea AS inline_content, blob_id
                       FROM pulsara_v3.assistant_visualizations
                       WHERE session_id=%s AND assistant_entry_id=%s AND ordinal=%s""",
                    (session_id, entry_id, visualization_ordinal),
                ).fetchone()
                row.update(content_digest=facts["content_digest"], content_size=facts["content_size"],
                           content_media_type=facts["media_type"], content_codec=facts["codec"])
                if "image_ref" in facts:
                    row.update({key: facts[key] for key in ("image_ref", "width", "height")})
            elif queue_item_id is not None:
                row = connection.execute(
                    "SELECT * FROM pulsara_v3.prompt_queue_items WHERE session_id=%s AND id=%s",
                    (session_id, queue_item_id),
                ).fetchone()
                if row is not None and str(row["status"]) != "PENDING":
                    raise CanonicalQueueContentNotPending(
                        queue_item_id=queue_item_id, status=str(row["status"]),
                        consumed_entry_id=str(row["consumed_entry_id"]) if row["consumed_entry_id"] else None,
                    )
            elif block_id:
                row = connection.execute(
                    "SELECT * FROM pulsara_v3.content_parts WHERE session_id=%s AND entry_id=%s AND id=%s",
                    (session_id, entry_id, block_id),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT * FROM pulsara_v3.transcript_entries WHERE session_id=%s AND id=%s",
                    (session_id, entry_id),
                ).fetchone()
            if row is None:
                raise KeyError(entry_id if not block_id else block_id)
            if image_ref_ordinal is not None:
                if (
                    queue_item_id is None
                    and str(row["entry_kind"])
                    not in {"USER_MESSAGE", "USER_STEER", "TOOL_RESULT"}
                ):
                    raise ValueError("entry kind cannot own image occurrences")
                from pulsara_agent.conversation_kernel.prompt_storage import (
                    resolve_canonical_prompt_image_reference,
                )

                return resolve_canonical_prompt_image_reference(
                    connection,
                    row=row,
                    ref_ordinal=image_ref_ordinal,
                    queue_item_id=queue_item_id,
                    transcript_entry_id=entry_id,
                )
            if visualization_ordinal is not None:
                return dict(row)
            if block_id:
                return _part_display_content(connection, row)
            return _owner_display_content(connection, row, queue=queue_item_id is not None)

    def tool_output_workspace(
        self, *, session_id: str, deadline_monotonic: float,
    ) -> str:
        """Resolve the already authorized browser session's workspace."""
        with self._connection(deadline_monotonic) as connection:
            return str(self._session(connection, session_id)["workspace_id"])

    def _resolve_reasoning_content(
        self,
        connection: Any,
        *,
        session_id: str,
        entry_id: str,
        block_id: str,
        ordinal: int,
    ) -> Mapping[str, object] | None:
        entry = connection.execute(
            """
            SELECT * FROM pulsara_v3.transcript_entries
            WHERE session_id = %s AND id = %s
            """,
            (session_id, entry_id),
        ).fetchone()
        if entry is None:
            return None
        if block_id != derive_id("reasoning-block", "provider-reasoning", entry_id, str(ordinal)):
            return None
        reasoning = self._reasoning_blocks(connection, entry)
        _reasoning_ids(entry_id, reasoning)
        if ordinal >= len(reasoning):
            return None
        content = reasoning[ordinal].text.encode("utf-8")
        return {
            "inline_content": content,
            "blob_id": None,
            "content_digest": "sha256:" + sha256(content).hexdigest(),
            "content_size": len(content),
            "content_media_type": "text/plain",
            "content_codec": "utf-8",
        }

    def _connection(self, deadline_monotonic: float):
        return self._provider.connection(
            lane=PostgresConnectionLane.INSPECTOR,
            row_factory=dict_row,
            deadline_monotonic=deadline_monotonic,
            isolation_level=IsolationLevel.REPEATABLE_READ,
        )

    @staticmethod
    def _session(connection: Any, session_id: str) -> Mapping[str, object]:
        row = connection.execute(
            """
            SELECT id, workspace_id, lifecycle, writer_generation,
                   latest_entry_sequence, latest_event_sequence, root_session_id,
                   latest_prompt_queue_sequence
            FROM pulsara_v3.sessions WHERE id = %s
            """,
            (session_id,),
        ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return row

    def _entries(
        self, connection: Any, rows: Iterable[Mapping[str, object]]
    ) -> tuple[wire.CanonicalEntry, ...]:
        rows = tuple(rows)
        relations = self._entry_relations(connection, rows)
        return tuple(entry for _, entry in self._entry_candidates(connection, rows, relations))

    def _entry_candidates(self, connection, rows, relations):
        """Adapt one candidate at a time from one carrier-sized raw window.

        Reuse the existing 16 MiB replay-carrier bound for raw transport, not a
        logical entry limit. libpq and adapted Python rows may overlap during
        fetchall, as before; the row framing also bounds container overhead.
        Only the current candidate's JSON/reasoning is decoded. Fork, notice,
        visualization and nonbatchable body owners release the raw window.
        """
        if not rows:
            return
        session_scope = str(relations[str(rows[0]["id"])]["session_scope"])
        eligible = {
            str(row["id"]) for row in rows
            if row["entry_kind"] in {"ASSISTANT_MESSAGE", "ASSISTANT_TOOL_REQUEST"}
            and not (row["entry_kind"] == "ASSISTANT_MESSAGE")
            and not relations[str(row["id"])]["may_have_notice"]
            and not relations[str(row["id"])]["has_visualizations"]
        }
        # The raw carrier below preserves UTF-8 JSONB text bytes. Other client
        # encodings retain the original driver path and its exact loader bytes.
        sizes = self._assistant_part_sizes(connection, str(rows[0]["session_id"]), eligible) if (
            len(eligible) > 1 and connection.info.encoding == "utf-8"
        ) else {}
        classified = set()
        batchable = set()
        pending = {}
        for index, row in enumerate(rows):
            entry_id = str(row["id"])
            related = relations[entry_id]
            barrier = (
                row["entry_kind"] == "ASSISTANT_MESSAGE"
            ) or related["may_have_notice"] or related["has_visualizations"]
            if barrier:
                pending.clear()
            if entry_id in eligible and entry_id not in classified and sizes:
                quote_ids = []
                quoted_bytes = 0
                for candidate in rows[index:]:
                    candidate_id = str(candidate["id"])
                    if candidate_id not in eligible or candidate_id in classified:
                        continue
                    body_bytes = sizes.get(candidate_id, 0)
                    if body_bytes is None or body_bytes > MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES:
                        classified.add(candidate_id)
                        continue
                    if quoted_bytes + body_bytes > MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES:
                        break
                    quote_ids.append(candidate_id)
                    quoted_bytes += body_bytes
                if quote_ids:
                    batchable.update(self._assistant_batchable_ids(connection, str(row["session_id"]), quote_ids))
                    classified.update(quote_ids)
            if entry_id in eligible and entry_id not in batchable:
                pending.clear()
            if entry_id in batchable and entry_id not in pending:
                batch_ids = []
                quoted_bytes = 0
                for candidate in rows[index:]:
                    candidate_id = str(candidate["id"])
                    facts = relations[candidate_id]
                    if ((candidate["entry_kind"] == "ASSISTANT_MESSAGE")
                        or facts["may_have_notice"] or facts["has_visualizations"]):
                        break
                    if candidate_id not in eligible:
                        continue
                    if candidate_id not in batchable:
                        break
                    body_bytes = sizes.get(candidate_id, 0)
                    if quoted_bytes + body_bytes > MAXIMUM_PROVIDER_REPLAY_PAYLOAD_BYTES:
                        break
                    quoted_bytes += body_bytes
                    batch_ids.append(candidate_id)
                if len(batch_ids) > 1:
                    pending = self._assistant_parts_batch(connection, str(row["session_id"]), batch_ids)
            parts = pending.pop(entry_id, None)
            entry = self._entry(connection, row, relations=relations, assistant_parts=parts, session_scope=session_scope)
            parts = None
            yield row, entry

    @staticmethod
    def _assistant_part_sizes(connection, session_id, entry_ids):
        values = connection.execute(
            """SELECT assistant_entry_id,
                 CASE WHEN bool_or(raw_bytes IS NULL) THEN NULL ELSE sum(raw_bytes) END AS raw_bytes FROM (
                 SELECT entry_id AS assistant_entry_id,
                   91::bigint + 2 * octet_length(entry_id) + octet_length(id)
                   + octet_length(session_id) + octet_length(workspace_id) + 9
                   + octet_length(type) + coalesce(octet_length(tool_call_id),0)
                   + coalesce(octet_length(tool_name),0)
                   + CASE WHEN pg_column_compression(tool_arguments) IS NOT NULL THEN NULL
                          ELSE coalesce(6 * pg_column_size(tool_arguments)::bigint,0) END
                   + coalesce(octet_length(inline_value),0) + coalesce(octet_length(blob_id),0)
                   + coalesce(octet_length(data_media_type),0) + coalesce(octet_length(data_codec),0) AS raw_bytes
                 FROM pulsara_v3.content_parts WHERE session_id=%s AND entry_id=ANY(%s)
                 UNION ALL
                 SELECT assistant_entry_id,
                   91::bigint + octet_length(assistant_entry_id) + octet_length(assistant_entry_kind)
                   + octet_length(session_id) + octet_length(workspace_id) + 6
                   + octet_length(codec_kind) + octet_length(payload_bytes) + octet_length(payload_digest) + 16
                 FROM pulsara_v3.provider_assistant_replay_fragments
                 WHERE session_id=%s AND assistant_entry_id=ANY(%s)
               ) sizes GROUP BY assistant_entry_id""",
            (session_id, list(entry_ids), session_id, list(entry_ids)),
        ).fetchall()
        return {str(value["assistant_entry_id"]):
                None if value["raw_bytes"] is None else int(value["raw_bytes"]) for value in values}

    @staticmethod
    def _assistant_batchable_ids(connection, session_id, entry_ids):
        # The caller has admitted the entire classification window by the raw
        # size quote. jsonb_each inspects just the top level, never recursively
        # walks or serializes nested values, so legal deep JSONB stays deferred.
        values = connection.execute(
            """SELECT e.id FROM pulsara_v3.transcript_entries e
               WHERE e.session_id=%s AND e.id=ANY(%s) AND NOT EXISTS (
                 SELECT 1 FROM pulsara_v3.content_parts b
                 WHERE b.session_id=e.session_id AND b.entry_id=e.id
                   AND b.tool_arguments IS NOT NULL AND CASE
                     WHEN jsonb_typeof(b.tool_arguments)<>'object' THEN TRUE
                     ELSE EXISTS (
                       SELECT 1 FROM jsonb_each(b.tool_arguments) AS fields(key,value)
                       WHERE CASE jsonb_typeof(fields.value)
                         WHEN 'object' THEN TRUE WHEN 'array' THEN TRUE
                         WHEN 'number' THEN scale(fields.value::numeric)>0 OR fields.value::numeric
                           NOT BETWEEN '-9223372036854775808'::numeric AND '9223372036854775807'::numeric
                         ELSE FALSE END
                     ) END
               )""",
            (session_id, entry_ids),
        ).fetchall()
        return {str(value["id"]) for value in values}

    @staticmethod
    def _assistant_parts_batch(connection, session_id, entry_ids):
        rows = connection.execute(
            """SELECT entry_id AS relation_entry_id, 'BLOCK' AS relation_kind,
                      id, session_id, workspace_id, entry_id, queue_item_id, ordinal, type,
                      inline_value, blob_id, tool_call_id, tool_name,
                      convert_to(tool_arguments::text,'UTF8') AS tool_arguments, data_media_type, data_codec,
                      NULL::text AS assistant_entry_kind, NULL::text AS codec_kind,
                      NULL::bytea AS payload_bytes, NULL::text AS payload_digest,
                      NULL::bigint AS payload_size, NULL::bigint AS item_count
               FROM pulsara_v3.content_parts WHERE session_id=%s AND entry_id=ANY(%s)
               UNION ALL
               SELECT assistant_entry_id, 'REPLAY', NULL::text, session_id, workspace_id,
                      NULL::text, NULL::text, NULL::integer, NULL::text, NULL::bytea,
                      NULL::text, NULL::text, NULL::text, NULL::bytea, NULL::text, NULL::text,
                      assistant_entry_kind, codec_kind, payload_bytes, payload_digest, payload_size, item_count::bigint
               FROM pulsara_v3.provider_assistant_replay_fragments
               WHERE session_id=%s AND assistant_entry_id=ANY(%s)
               ORDER BY relation_entry_id, relation_kind, ordinal""",
            (session_id, entry_ids, session_id, entry_ids), binary=True,
        ).fetchall()
        parts = {entry_id: ([], None) for entry_id in entry_ids}
        for row in rows:
            entry_id = str(row["relation_entry_id"])
            if row["relation_kind"] == "BLOCK":
                parts[entry_id][0].append(row)
            else:
                parts[entry_id] = (parts[entry_id][0], row)
        return parts

    @staticmethod
    def _entry_relations(connection, rows):
        """Read small relations for one already bounded canonical entry set.

        This deliberately excludes blocks, replay carriers, notice detail and
        fork TEXT/blob bodies. _entry_candidates separately bounds raw body
        transport; all body adaptation/validation stays candidate-local.
        """
        if not rows:
            return {}
        session_id = str(rows[0]["session_id"])
        if any(str(row["session_id"]) != session_id for row in rows):
            raise ValueError("entry relation set crosses canonical sessions")
        values = connection.execute(
            f"""SELECT e.id AS relation_entry_id,
                      CASE WHEN session.root_session_id IS NULL THEN 'ROOT' ELSE 'SUBAGENT' END AS session_scope,
                      result.id AS tool_result_id, result.attempt_id, result.tool_call_entry_id, result.tool_call_id,
                      invocation.id AS invocation_id, invocation.source_kind, invocation.source_exec_attempt_id,
                      invocation.call_sequence, invocation.tool_name, invocation.original_arguments,
                      result.result_state, result.result_facts, result.public_fields,
                      result.output_unavailability_reason IS NULL AS output_body_available,
                      result.output_unavailability_reason,
                      queue.id AS queue_item_id, queue.command_id, queue.delivery_mode, queue.source_session_id, queue.source_work_id,
                      queue.source_turn_id, queue.source_tool_attempt_id, queue.work_title,
                      queue.source_cell_id, queue.source_record_sequence, queue.cell_output_kind,
                      {_ENTRY_ROOT_FINAL_SQL} AS root_final,
                      CASE e.entry_owner_kind
                        WHEN 'EXECUTED_TURN' THEN t.status='INTERRUPTED'
                        WHEN 'IMPORTED_HISTORY' THEN g.interruption_outcome IS NOT NULL
                        ELSE FALSE END AS may_have_notice,
                      EXISTS (SELECT 1 FROM pulsara_v3.assistant_visualizations v
                        WHERE e.entry_kind='ASSISTANT_MESSAGE'
                          AND v.session_id=e.session_id AND v.assistant_entry_id=e.id) AS has_visualizations,
                      EXISTS (SELECT 1 FROM pulsara_v3.provider_assistant_replay_fragments replay
                        WHERE e.entry_kind='ASSISTANT_MESSAGE'
                          AND replay.session_id=e.session_id AND replay.assistant_entry_id=e.id) AS has_replay
               FROM pulsara_v3.transcript_entries e
               JOIN pulsara_v3.sessions session ON session.id=e.session_id
               LEFT JOIN pulsara_v3.turns t ON e.entry_owner_kind='EXECUTED_TURN' AND t.session_id=e.session_id AND t.id=e.turn_id
               LEFT JOIN pulsara_v3.imported_history_groups g ON e.entry_owner_kind='IMPORTED_HISTORY'
                 AND g.session_id=e.session_id AND g.id=e.imported_history_group_id
               LEFT JOIN pulsara_v3.tool_results result
                 ON e.entry_kind='TOOL_RESULT' AND result.session_id=e.session_id AND result.result_entry_id=e.id
               LEFT JOIN pulsara_v3.tool_invocations invocation
                 ON invocation.session_id=result.session_id AND invocation.id=result.invocation_id
               LEFT JOIN LATERAL (
                 SELECT id, command_id, delivery_mode, source_session_id, source_work_id, source_turn_id, source_tool_attempt_id, work_title, source_cell_id, source_record_sequence, cell_output_kind FROM pulsara_v3.prompt_queue_items
                 WHERE e.entry_owner_kind='EXECUTED_TURN' AND e.entry_kind IN ('USER_MESSAGE', 'USER_STEER', 'TERMINAL_OBSERVATION')
                   AND session_id=e.session_id AND consumed_entry_id=e.id LIMIT 1
               ) queue ON true
               WHERE e.session_id=%s AND e.id=ANY(%s)""",
            (session_id, [str(row["id"]) for row in rows]),
        ).fetchall()
        result = {str(value["relation_entry_id"]): value for value in values}
        return result

    def _entry(self, connection: Any, row: Mapping[str, object], *, relations=None, assistant_parts=None, session_scope=None) -> wire.CanonicalEntry:
        from pulsara_agent.conversation_kernel.fork_history import read_fork_anchor
        from pulsara_agent.conversation_kernel.reader import historical_source_attribution
        stored_row = row
        row = historical_source_attribution(row)
        entry_id = str(row["id"])
        related = None if relations is None else relations[entry_id]
        if session_scope is None:
            session_scope = (str(related["session_scope"]) if related is not None
                             else _session_scope(connection, str(row["session_id"])))
        root_assistant = row["entry_kind"] == "ASSISTANT_MESSAGE"
        combined_assistant = row["entry_kind"] in {"ASSISTANT_MESSAGE", "ASSISTANT_TOOL_REQUEST"} and not root_assistant
        replay = None
        # The canonical parent-kind trigger permits blocks only on assistant
        # entries. Other kinds cannot own a row to display here.
        if combined_assistant:
            blocks, replay = (assistant_parts if assistant_parts is not None
                              else self._assistant_parts(connection, str(row["session_id"]), entry_id))
            if assistant_parts is not None:
                # Match the original fetchall adaptation point, after source
                # attribution and before the candidate's content/replay checks.
                loader_type = connection.adapters.get_loader(3802, Format.TEXT)
                loader = loader_type(3802, connection)
                for block in blocks:
                    if block["tool_arguments"] is not None:
                        block["tool_arguments"] = loader.load(block["tool_arguments"])
        else:
            blocks = connection.execute(
                """
                SELECT * FROM pulsara_v3.content_parts
                WHERE session_id = %s AND entry_id = %s
                ORDER BY ordinal
                """,
                (row["session_id"], entry_id),
            ).fetchall() if root_assistant else ()
        root_final = False
        if root_assistant and related is not None:
            root_final = bool(related["root_final"])
        elif root_assistant:
            final = connection.execute(
                f"""SELECT {_ENTRY_ROOT_FINAL_SQL} AS root_final
                   FROM pulsara_v3.transcript_entries AS e
                   LEFT JOIN pulsara_v3.turns AS t
                     ON e.entry_owner_kind = 'EXECUTED_TURN'
                    AND t.session_id = e.session_id AND t.id = e.turn_id
                   LEFT JOIN pulsara_v3.imported_history_groups AS g
                     ON e.entry_owner_kind = 'IMPORTED_HISTORY'
                    AND g.session_id = e.session_id AND g.id = e.imported_history_group_id
                   WHERE e.session_id = %s AND e.id = %s""",
                (row["session_id"], entry_id),
            ).fetchone()
            root_final = bool(final and final["root_final"])
        result = wire.CanonicalEntry(
            entry_id=entry_id,
            turn_id=str(row["turn_id"] if row["entry_owner_kind"] == "EXECUTED_TURN" else row["imported_history_group_id"]),
            entry_owner_kind=str(row["entry_owner_kind"]),
            root_final=root_final,
            fork_eligible=(
                root_assistant
                and session_scope == "ROOT"
                and read_fork_anchor(connection, str(row["session_id"]), entry_id, candidate_blocks=blocks) is not None
            ),
            entry_sequence=int(row["entry_sequence"]),
            entry_kind=_entry_kind(str(row["entry_kind"])),
            scope_kind=_scope_kind(session_scope),
            context_binding_revision_id=str(row["context_binding_revision_id"] or ""),
            provider_input_through_sequence=int(
                row["provider_input_through_sequence"] or 0
            ),
            content=_content_reference(_owner_display_content(connection, row)),
            accepted_at_utc=_utc(row["accepted_at"]),
            input_origin=str(row["input_origin"] or ""),
        )
        if row["scheduled_input"] is not None:
            result.scheduled_input.CopyFrom(wire.ScheduledInputProvenance(**row["scheduled_input"]))
        if row["entry_kind"] == "TOOL_RESULT":
            tool_result = related if related is not None and related["tool_result_id"] is not None else None
            if related is None:
                tool_result = connection.execute(
                    """SELECT result.attempt_id, result.tool_call_entry_id, result.tool_call_id, result.result_state,
                              invocation.id AS invocation_id, invocation.source_kind, invocation.source_exec_attempt_id,
                              invocation.call_sequence, invocation.tool_name, invocation.original_arguments, result.result_facts,
                              result.public_fields, result.output_unavailability_reason IS NULL AS output_body_available,
                              output_unavailability_reason
                       FROM pulsara_v3.tool_results result
                       JOIN pulsara_v3.tool_invocations invocation
                         ON invocation.session_id=result.session_id AND invocation.id=result.invocation_id
                       WHERE result.session_id=%s AND result.result_entry_id=%s""",
                    (row["session_id"], entry_id),
                ).fetchone()
            if tool_result is None:
                raise ValueError("canonical tool result is missing its relational row")
            result.tool_result.CopyFrom(wire.CanonicalToolResult(
                assistant_entry_id=str(tool_result["tool_call_entry_id"] or ""),
                attempt_id=str(tool_result["attempt_id"] or ""),
                invocation_id=str(tool_result["invocation_id"] or ""),
                source_kind=str(tool_result["source_kind"] or ""),
                source_exec_attempt_id=str(tool_result["source_exec_attempt_id"] or ""),
                call_sequence=int(tool_result["call_sequence"] or 0),
                tool_name=str(tool_result["tool_name"] or ""),
                original_arguments_json=(json.dumps(tool_result["original_arguments"], ensure_ascii=False) if tool_result["original_arguments"] is not None else ""),
                tool_call_id=str(tool_result["tool_call_id"]),
                result_state=str(tool_result["result_state"]),
                result_facts_json=json.dumps(tool_result["result_facts"], ensure_ascii=False, separators=(",", ":")),
                output_body_available=bool(tool_result["output_body_available"]),
                source_coverage="COMPLETE",
                output_unavailability_reason=str(tool_result["output_unavailability_reason"] or ""),
            ))
        if (
            row["entry_owner_kind"] == "EXECUTED_TURN"
            and row["entry_kind"] in {"USER_MESSAGE", "USER_STEER", "TERMINAL_OBSERVATION"}
        ):
            source = related if related is not None and related["queue_item_id"] is not None else None
            if related is None:
                source = connection.execute(
                    """
                    SELECT id, command_id, delivery_mode, source_session_id, source_work_id, source_turn_id, source_tool_attempt_id, work_title, source_cell_id, source_record_sequence, cell_output_kind
                    FROM pulsara_v3.prompt_queue_items
                    WHERE session_id = %s AND consumed_entry_id = %s
                    """,
                    (row["session_id"], entry_id),
                ).fetchone()
            if source is not None:
                result.input_source.CopyFrom(wire.CanonicalInputSource(
                    queue_item_id=str(source["id"] if related is None else source["queue_item_id"]),
                    command_id=str(source["command_id"] or ""),
                    delivery_mode=str(source["delivery_mode"]),
                    source_session_id=str(source["source_session_id"] or ""),
                    source_work_id=str(source["source_work_id"] or ""),
                    source_turn_id=str(source["source_turn_id"] or ""),
                    source_tool_attempt_id=str(source["source_tool_attempt_id"] or ""),
                    source_cell_id=str(source["source_cell_id"] or ""),
                    source_record_sequence=int(source["source_record_sequence"] or 0),
                    cell_output_kind=str(source["cell_output_kind"] or ""),
                ))
                if row["input_origin"] == "AGENT_INSTRUCTION" and source["work_title"] is not None:
                    result.input_source.work_title = source["work_title"]
        if row["entry_kind"] == "TERMINAL_OBSERVATION":
            # Imported Cell entries retain provenance without inventing a live
            # queue, source turn or executable attempt in the child session.
            result.input_source.source_cell_id = str(row["source_cell_id"])
            result.input_source.source_record_sequence = int(row["source_record_sequence"])
            result.input_source.cell_output_kind = str(row["cell_output_kind"])
        if combined_assistant:
            reasoning = self._project_reasoning_blocks(stored_row, replay)
        elif root_assistant and related is not None and not related["has_replay"]:
            reasoning = ()
        else:
            reasoning = self._reasoning_blocks(connection, stored_row)
        reasoning_ids = _reasoning_ids(entry_id, reasoning)
        for ordinal, reasoning in enumerate(reasoning):
            content = reasoning.text.encode("utf-8")
            target = result.reasoning_blocks.add(
                block_id=reasoning_ids[ordinal],
                ordinal=ordinal,
                presentation_kind=(
                    wire.REASONING_PRESENTATION_SUMMARY
                    if reasoning.presentation_kind is ReasoningPresentationKind.SUMMARY
                    else wire.REASONING_PRESENTATION_FULL
                ),
            )
            target.content.CopyFrom(_reasoning_content_reference(content))
        for block in blocks:
            arguments = (
                canonical_json_bytes(dict(block["tool_arguments"]))
                if block["tool_arguments"] is not None
                else b""
            )
            item = result.blocks.add(
                block_id=str(block["id"]),
                ordinal=int(block["ordinal"]),
                block_kind=str(block["type"]).upper(),
                tool_call_id=str(block["tool_call_id"] or ""),
                tool_name=str(block["tool_name"] or ""),
                # A display prefix can end in the middle of a UTF-8 code point.
                # Let the stdlib decoder retain that unfinished suffix; the
                # canonical arguments and their digest remain complete.
                tool_arguments_preview=codecs.utf_8_decode(
                    arguments[:MAXIMUM_TOOL_ARGUMENT_PREVIEW_BYTES], "strict", False
                )[0].encode("utf-8"),
                tool_arguments_truncated=(
                    len(arguments) > MAXIMUM_TOOL_ARGUMENT_PREVIEW_BYTES
                ),
                tool_arguments_digest=(
                    "sha256:" + sha256(arguments).hexdigest() if arguments else ""
                ),
                tool_arguments_size=len(arguments),
            )
            if block["type"] in ("text", "data"):
                item.content.CopyFrom(_content_reference(_part_display_content(connection, block, metadata_only=True)))
        if row["entry_kind"] == "ASSISTANT_MESSAGE" and (related is None or related["has_visualizations"]):
            from pulsara_agent.conversation_kernel.visualization import saved_visualizations
            for facts in saved_visualizations(connection, str(row["session_id"]), entry_id):
                result.visualizations.add(**facts)
        return result

    @staticmethod
    def _assistant_parts(connection, session_id: str, entry_id: str):
        blocks = connection.execute(
            "SELECT * FROM pulsara_v3.content_parts WHERE session_id=%s AND entry_id=%s ORDER BY ordinal",
            (session_id, entry_id),
        ).fetchall()
        replay = connection.execute(
            """SELECT assistant_entry_kind,codec_kind,payload_bytes,payload_digest,payload_size,item_count
               FROM pulsara_v3.provider_assistant_replay_fragments WHERE session_id=%s AND assistant_entry_id=%s""",
            (session_id, entry_id),
        ).fetchone()
        return blocks, replay

    @staticmethod
    def _reasoning_blocks(
        connection: Any,
        entry: Mapping[str, object],
    ) -> tuple[ProviderVisibleReasoningBlock, ...]:
        entry_kind = str(entry["entry_kind"])
        if entry_kind not in {"ASSISTANT_MESSAGE", "ASSISTANT_TOOL_REQUEST"}:
            return ()
        row = connection.execute(
            """
            SELECT assistant_entry_kind, codec_kind, payload_bytes,
                   payload_digest, payload_size, item_count
            FROM pulsara_v3.provider_assistant_replay_fragments
            WHERE session_id = %s AND assistant_entry_id = %s
            """,
            (entry["session_id"], entry["id"]),
        ).fetchone()
        return CanonicalProtocolReader._project_reasoning_blocks(entry, row)

    @staticmethod
    def _project_reasoning_blocks(entry: Mapping[str, object], row: Mapping[str, object] | None):
        if row is None:
            return ()
        if str(row["assistant_entry_kind"]) != str(entry["entry_kind"]):
            raise RuntimeError("assistant provider replay kind drifted")
        try:
            return project_provider_visible_reasoning(
                codec_kind=ProviderAssistantReplayCodecKind(str(row["codec_kind"])),
                payload_bytes=bytes(row["payload_bytes"]),
                expected_payload_digest=str(row["payload_digest"]),
                expected_payload_size=int(row["payload_size"]),
                expected_item_count=int(row["item_count"]),
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeError("assistant provider replay body is corrupt") from exc

    def _control(
        self,
        connection: Any,
        *,
        session_id: str,
        lifecycle: str,
        maximum_items: int,
        entry_sequence_floor: int,
        maximum_serialized_bytes: int = MAXIMUM_SNAPSHOT_BYTES,
    ) -> wire.CanonicalControl:
        active_turn_total = int(connection.execute(
            "SELECT count(*) AS total FROM pulsara_v3.turns WHERE session_id = %s AND status = 'RUNNING'",
            (session_id,),
        ).fetchone()["total"])
        turns = tuple(connection.execute(
            """SELECT * FROM pulsara_v3.turns WHERE session_id = %s AND status = 'RUNNING'
               ORDER BY accepted_at, id LIMIT %s""",
            (session_id, maximum_items),
        ).fetchall())
        queue_total = int(
            connection.execute(
                """SELECT count(*) AS total FROM pulsara_v3.prompt_queue_items
                   WHERE session_id = %s AND status = 'PENDING' AND delivery_mode = 'NEW_TURN'""",
                (session_id,),
            ).fetchone()["total"]
        )
        active_target = str(turns[0]["id"]) if turns else None
        steer_total = int(connection.execute(
            """SELECT count(*) AS total FROM pulsara_v3.prompt_queue_items
               WHERE session_id=%s AND status='PENDING' AND delivery_mode='STEER_ACTIVE_TURN'
                 AND target_turn_id=%s""", (session_id, active_target),
        ).fetchone()["total"])
        active_plan = connection.execute(
            """
            SELECT * FROM pulsara_v3.plan_workflows
            WHERE session_id = %s AND status = 'ACTIVE'
            """,
            (session_id,),
        ).fetchone()
        open_plan = connection.execute(
            """
            SELECT i.*, b.tool_arguments
            FROM pulsara_v3.plan_interactions AS i
            JOIN pulsara_v3.content_parts AS b
              ON b.session_id = i.session_id
             AND b.entry_id = i.assistant_entry_id
             AND b.tool_call_id = i.tool_call_id
            WHERE i.session_id = %s AND i.status = 'OPEN'
            """,
            (session_id,),
        ).fetchone()
        latest_handoff = connection.execute(
            """
            SELECT w.*,
                   i.id AS interaction_id,
                   ce.id AS claim_entry_id,
                   cq.id AS claim_queue_item_id,
                   EXISTS (
                       SELECT 1 FROM pulsara_v3.plan_workflows AS newer
                       WHERE newer.session_id = w.session_id
                         AND newer.workflow_ordinal > w.workflow_ordinal
                   ) AS superseded
            FROM pulsara_v3.plan_workflows AS w
            LEFT JOIN LATERAL (
                SELECT id FROM pulsara_v3.plan_interactions
                WHERE session_id = w.session_id
                  AND plan_workflow_id = w.id
                  AND status IN ('CANCELLED', 'ABORTED')
                ORDER BY interaction_ordinal DESC LIMIT 1
            ) AS i ON TRUE
            LEFT JOIN LATERAL (
                SELECT id FROM pulsara_v3.transcript_entries
                WHERE session_id = w.session_id
                  AND entry_owner_kind = 'EXECUTED_TURN'
                  AND source_plan_workflow_id = w.id
                  AND source_plan_handoff_kind IN (
                      'CANCELLED_PLAN', 'FORCE_EXITED_PLAN'
                  )
                ORDER BY entry_sequence LIMIT 1
            ) AS ce ON TRUE
            LEFT JOIN LATERAL (
                SELECT id FROM pulsara_v3.prompt_queue_items
                WHERE session_id = w.session_id
                  AND pending_plan_handoff_workflow_id = w.id
                ORDER BY queue_sequence LIMIT 1
            ) AS cq ON TRUE
            WHERE w.session_id = %s
              AND w.status IN ('CANCELLED', 'FORCE_EXITED')
            ORDER BY w.workflow_ordinal DESC LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        latest_context_compaction = connection.execute(
            """
            SELECT revision.turn_id,
                   revision.id AS context_binding_revision_id,
                   revision.source_through_sequence,
                   event.accepted_at,
                   coalesce((
                       SELECT max(entry.entry_sequence)
                       FROM pulsara_v3.agent_events AS prior
                       JOIN pulsara_v3.transcript_entries AS entry
                         ON entry.entry_owner_kind = 'EXECUTED_TURN' AND entry.session_id = prior.session_id
                        AND entry.id = prior.subject_entry_id
                       WHERE prior.session_id = event.session_id
                         AND prior.event_sequence < event.event_sequence
                   ), 0) AS adopted_after_entry_sequence
            FROM pulsara_v3.agent_events AS event
            JOIN pulsara_v3.turn_context_binding_revisions AS revision
              ON revision.session_id = event.session_id
             AND revision.id = event.subject_context_binding_revision_id
            JOIN pulsara_v3.turns AS turn
              ON turn.session_id = revision.session_id
             AND turn.id = revision.turn_id
            WHERE event.session_id = %s
              AND event.event_type = 'CompactionAdopted'
            ORDER BY event.event_sequence DESC
            LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        session_scope = _session_scope(connection, session_id)
        result = wire.CanonicalControl(
            session_lifecycle=lifecycle,
            prompt_queue_total_count=queue_total,
            active_turn_total_count=active_turn_total,
            pending_steer_total_count=steer_total,
            pending_steer_target_turn_id=active_target or "",
        )
        genesis = connection.execute(
            "SELECT base_kind, source_through_sequence FROM pulsara_v3.session_context_genesis WHERE session_id = %s",
            (session_id,),
        ).fetchone()
        if genesis is not None:
            result.initial_context_base.CopyFrom(wire.InitialContextBase(
                base_kind=str(genesis["base_kind"]),
                source_through_sequence=int(genesis["source_through_sequence"]),
                display_after_entry_sequence=int(genesis["source_through_sequence"]),
            ))
        latest_root = connection.execute(
            LATEST_ROOT_TURN_SQL,
            (session_id,),
        ).fetchone()
        if latest_root is not None:
            result.latest_root_turn.CopyFrom(wire.LatestRootTurnControl(
                turn_id=str(latest_root["id"]),
                status=str(latest_root["status"]),
                terminal_reason=str(latest_root["terminal_reason"] or ""),
            ))
        for row in turns:
            target = result.active_turns.add(
                turn_id=str(row["id"]),
                scope_kind=_scope_kind(session_scope),
                status=str(row["status"]),
                accepted_at_utc=_utc(row["accepted_at"]),
            )
            if row["permission_snapshot_id"] is not None:
                target.permission.CopyFrom(_permission_projection(row))
        if active_plan is not None:
            result.active_plan_workflow.CopyFrom(
                wire.PlanWorkflowControl(
                    workflow_id=str(active_plan["id"]),
                    workflow_ordinal=int(active_plan["workflow_ordinal"]),
                    workflow_revision=int(active_plan["workflow_revision"]),
                    status=str(active_plan["status"]),
                    entered_by=str(active_plan["entered_by"]),
                    resume_permission_mode=_permission_mode(
                        str(active_plan["resume_permission_mode"])
                    ),
                )
            )
        if open_plan is not None:
            frozen = freeze_json(dict(open_plan["tool_arguments"]))
            if not isinstance(frozen, FrozenJsonObjectFact):
                raise CanonicalProtocolResourceExhausted(
                    "open Plan content is not a canonical object"
                )
            target = wire.PlanInteractionControl(
                interaction_id=str(open_plan["id"]),
                workflow_id=str(open_plan["plan_workflow_id"]),
                kind=str(open_plan["kind"]),
                status=str(open_plan["status"]),
                interaction_ordinal=int(open_plan["interaction_ordinal"]),
                expires_at_utc=_utc(open_plan["accepted_at"] + timedelta(seconds=PLAN_INTERACTION_WAIT_SECONDS)),
            )
            if str(open_plan["kind"]) == "QUESTION":
                question = extract_plan_question(
                    interaction_id=str(open_plan["id"]),
                    arguments=frozen,
                )
                target.typed_content_fingerprint = question.typed_content_fingerprint
                target.option_count = len(question.options)
            else:
                draft = extract_plan_draft(
                    interaction_id=str(open_plan["id"]),
                    assistant_entry_id=str(open_plan["assistant_entry_id"]),
                    tool_call_id=str(open_plan["tool_call_id"]),
                    request_semantic_digest=str(open_plan["request_semantic_digest"]),
                    arguments=frozen,
                )
                target.draft_utf8_size = draft.identity.plan_utf8_size
                target.draft_utf8_digest = draft.identity.plan_utf8_digest
                target.summary_present = draft.summary is not None
            result.open_plan_interaction.CopyFrom(target)
        if latest_handoff is not None:
            claimed = (
                latest_handoff["claim_entry_id"] is not None
                or latest_handoff["claim_queue_item_id"] is not None
            )
            disposition = (
                wire.PLAN_HANDOFF_CLAIMED
                if claimed
                else (
                    wire.PLAN_HANDOFF_SUPERSEDED
                    if bool(latest_handoff["superseded"])
                    else wire.PLAN_HANDOFF_PENDING
                )
            )
            result.latest_plan_handoff.CopyFrom(
                wire.PlanHandoffControl(
                    workflow_id=str(latest_handoff["id"]),
                    interaction_id=str(latest_handoff["interaction_id"] or ""),
                    handoff_kind=(
                        "CANCELLED_PLAN"
                        if str(latest_handoff["status"]) == "CANCELLED"
                        else "FORCE_EXITED_PLAN"
                    ),
                    disposition=disposition,
                    claim_entry_id=str(latest_handoff["claim_entry_id"] or ""),
                    claim_queue_item_id=str(
                        latest_handoff["claim_queue_item_id"] or ""
                    ),
                    resume_permission_mode=_permission_mode(
                        str(latest_handoff["resume_permission_mode"])
                    ),
                )
            )
        if latest_context_compaction is not None:
            result.latest_context_compaction.CopyFrom(
                wire.ContextCompactionControl(
                    turn_id=str(latest_context_compaction["turn_id"]),
                    context_binding_revision_id=str(
                        latest_context_compaction["context_binding_revision_id"]
                    ),
                    source_through_sequence=int(
                        latest_context_compaction["source_through_sequence"]
                    ),
                    adopted_after_entry_sequence=int(
                        latest_context_compaction["adopted_after_entry_sequence"]
                    ),
                    accepted_at_utc=_utc(latest_context_compaction["accepted_at"]),
                )
            )
        self._set_tool_attempt_control(
            result, connection, session_id=session_id,
            maximum_items=maximum_items, entry_sequence_floor=entry_sequence_floor,
        )
        # The negotiated item/frame bounds limit this read, never the number
        # of accepted inputs. Each lane gets its own half of the remaining wire
        # budget, so future inputs cannot displace current-turn supplements.
        # Complete records beyond the section remain available by exact lane
        # and queue_sequence through queue_page; no body is clipped.
        result.prompt_queue_next_cursor = (1 << 64) - 1
        result.pending_steer_next_cursor = (1 << 64) - 1
        lane_bytes = max(0, maximum_serialized_bytes - result.ByteSize()) // 2
        future_limit = min(queue_total, (maximum_items + 1) // 2)
        steer_limit = min(steer_total, maximum_items - future_limit)
        future_limit = min(queue_total, maximum_items - steer_limit)
        selected = []
        for mode, target, total, item_limit, cursor_field in (
            ("NEW_TURN", None, queue_total, future_limit, "prompt_queue_next_cursor"),
            ("STEER_ACTIVE_TURN", active_target, steer_total, steer_limit, "pending_steer_next_cursor"),
        ):
            rows = connection.execute(
                """SELECT * FROM pulsara_v3.prompt_queue_items
                   WHERE session_id=%s AND status='PENDING' AND delivery_mode=%s
                     AND (%s::text IS NULL OR target_turn_id=%s)
                   ORDER BY queue_sequence LIMIT %s""",
                (session_id, mode, target, target, item_limit),
            ).fetchall() if total else ()
            used, loaded, cursor = 0, 0, 0
            for row in rows:
                item = self._queue_control(connection, row)
                size = item.ByteSize() + 8
                if used + size > lane_bytes:
                    break
                selected.append(item)
                used += size
                loaded += 1
                cursor = item.queue_sequence
            if loaded < total:
                setattr(result, cursor_field, cursor)
            else:
                result.ClearField(cursor_field)
        result.prompt_queue.extend(sorted(selected, key=lambda item: item.queue_sequence))
        return result

    @staticmethod
    def _set_tool_attempt_control(
        result: wire.CanonicalControl,
        connection: Any,
        *,
        session_id: str,
        maximum_items: int,
        entry_sequence_floor: int,
    ) -> None:
        # The schema admits at most one result per invocation and binds any
        # result attempt to that invocation. The scalar lookup uses the unique
        # key without a join plan that can rescan the whole session per attempt.
        attempts = tuple(connection.execute(
            """SELECT a.id, a.assistant_entry_id, a.invocation_id, a.tool_call_id,
                      invocation.source_kind, invocation.source_exec_attempt_id, invocation.turn_id,
                      coalesce(invocation.tool_name, part.tool_name) AS tool_name,
                      count(*) OVER () AS unresolved_total
               FROM pulsara_v3.tool_execution_attempts AS a
               JOIN pulsara_v3.tool_invocations invocation
                 ON invocation.session_id=a.session_id AND invocation.id=a.invocation_id
               LEFT JOIN pulsara_v3.content_parts AS part
                 ON part.session_id=invocation.session_id AND part.entry_id=invocation.assistant_entry_id
                AND part.tool_call_id=invocation.tool_call_id
               LEFT JOIN pulsara_v3.transcript_entries AS e
                 ON e.entry_owner_kind = 'EXECUTED_TURN' AND e.session_id = a.session_id AND e.id = a.assistant_entry_id
               JOIN pulsara_v3.turns AS t
                 ON t.session_id=invocation.session_id AND t.id=invocation.turn_id
               WHERE a.session_id = %s
                 AND (SELECT r.attempt_id FROM pulsara_v3.tool_results AS r
                      WHERE r.session_id=a.session_id AND r.invocation_id=a.invocation_id)
                     IS DISTINCT FROM a.id
                 AND (e.entry_sequence >= %s OR t.status = 'RUNNING' OR invocation.source_kind='CODE_MODE_CALL')
               ORDER BY a.started_at, a.id LIMIT %s""",
            (session_id, entry_sequence_floor, maximum_items),
        ).fetchall())
        result.tool_attempt_total_count = int(attempts[0]["unresolved_total"]) if attempts else 0
        result.ClearField("tool_attempts")
        for row in attempts:
            result.tool_attempts.add(
                attempt_id=str(row["id"]),
                assistant_entry_id=str(row["assistant_entry_id"] or ""),
                invocation_id=str(row["invocation_id"]),
                source_kind=str(row["source_kind"]),
                source_exec_attempt_id=str(row["source_exec_attempt_id"] or ""),
                turn_id=str(row["turn_id"]),
                tool_name=str(row["tool_name"] or ""),
                tool_call_id=str(row["tool_call_id"]),
            )


def _permission_mode(value: str) -> int:
    return {
        PermissionMode.ACCEPT_EDITS.value: wire.PERMISSION_MODE_ACCEPT_EDITS,
        PermissionMode.READ_ONLY.value: wire.PERMISSION_MODE_READ_ONLY,
        PermissionMode.ASK_PERMISSIONS.value: wire.PERMISSION_MODE_ASK_PERMISSIONS,
        PermissionMode.BYPASS_PERMISSIONS.value: (
            wire.PERMISSION_MODE_BYPASS_PERMISSIONS
        ),
    }[value]


def _permission_projection(row: Mapping[str, object]):
    return wire.RunPermissionProjection(
        permission_snapshot_id=str(row["permission_snapshot_id"]),
        requested_mode=_permission_mode(str(row["requested_permission_mode"])),
        effective_mode=_permission_mode(str(row["effective_permission_mode"])),
        admission_source=str(row["permission_admission_source"]),
        overlay=str(row["permission_overlay"]),
        plan_context_ordinal=int(row["permission_plan_context_ordinal"]),
        plan_workflow_id=str(row["permission_plan_workflow_id"] or ""),
        plan_workflow_revision=int(row["permission_plan_revision_at_admission"] or 0),
        inherited_from_turn_id=str(row["permission_inherited_from_turn_id"] or ""),
        snapshot_fingerprint=str(row["permission_snapshot_fingerprint"]),
    )


def _bounded(value: int, hard: int, label: str) -> None:
    if not 1 <= value <= hard:
        raise ValueError(f"{label} is outside the Protocol v3 bound")


def _bounded_bytes(value: int, hard: int, label: str) -> None:
    if not 1024 <= value <= hard:
        raise ValueError(f"{label} is outside the Protocol v3 byte bound")


def _wire_size(message: Message) -> int:
    return len(message.SerializeToString(deterministic=True))


def _entries_wire_size(entries: tuple[wire.CanonicalEntry, ...]) -> int:
    # Each repeated-message value has a tag and length prefix.  Eight bytes per
    # item is a conservative upper bound for the fixed Protocol v3 entry cap.
    return sum(_wire_size(entry) + 8 for entry in entries) + 512


def _utc(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return str(value)


def _scope_kind(value: str) -> int:
    if value == "ROOT":
        return wire.ROOT
    if value == "SUBAGENT":
        return wire.SUBAGENT
    raise RuntimeError("unknown canonical conversation scope")


def _entry_kind(value: str) -> int:
    try:
        return getattr(wire, value)
    except AttributeError as exc:
        raise RuntimeError("unknown canonical entry kind") from exc


def _display_content(content: bytes, *, media_type="text/plain", codec="utf-8"):
    return {"inline_content": content, "blob_id": None,
            "content_digest": "sha256:" + sha256(content).hexdigest(),
            "content_size": len(content), "content_media_type": media_type, "content_codec": codec}


def _part_display_content(connection, row, *, metadata_only=False):
    if metadata_only and row["blob_id"] is not None and row["type"] in {"text", "data"}:
        blob = connection.execute(
            "SELECT logical_digest,logical_size,media_type,codec FROM pulsara_v3.blobs WHERE id=%s",
            (row["blob_id"],),
        ).fetchone()
        if blob is None:
            raise ConversationKernelConflict("display content blob is missing")
        return {"inline_content": None, "blob_id": row["blob_id"],
                "content_digest": blob["logical_digest"], "content_size": blob["logical_size"],
                "content_media_type": blob["media_type"], "content_codec": blob["codec"]}
    from pulsara_agent.conversation_kernel.content_parts import decode_content_part
    part = decode_content_part(connection, row)
    if part.type == "text":
        return _display_content(part.value.encode("utf-8"))
    if part.type == "data":
        return _display_content(part.value, media_type=part.data_media_type, codec=part.data_codec)
    raise ValueError("this content part has no standalone display body")


def _owner_display_content(connection, row, *, queue=False):
    from pulsara_agent.conversation_kernel.content_parts import read_content_parts
    owner = {"queue_item_id": str(row["id"])} if queue else {"entry_id": str(row["id"])}
    limits = {}
    if queue:
        if row["status"] == "CONSUMED":
            owner = {"entry_id": str(row["consumed_entry_id"])}
        elif row["work_inputs"]:
            instruction = row["work_inputs"][0]
            limits = {"ordinal_start": instruction["content_start"],
                      "ordinal_stop": instruction["content_start"] + instruction["content_count"]}
    elif row["entry_kind"] in {"ASSISTANT_MESSAGE", "ASSISTANT_TOOL_REQUEST"}:
        return _display_content(b"")
    elif row["entry_kind"] == "TOOL_RESULT":
        from pulsara_agent.conversation_kernel.tool_outputs import read_accepted_tool_business_value
        from pulsara_agent.ports.tool_execution import encode_tool_public_json
        result = connection.execute(
            "SELECT * FROM pulsara_v3.tool_results WHERE session_id=%s AND result_entry_id=%s",
            (row["session_id"], row["id"]),
        ).fetchone()
        if result is None:
            raise ValueError("canonical tool result is missing its relational row")
        if result["output_unavailability_reason"] is not None:
            return _display_content(("Tool result content could not be accepted: " + result["output_unavailability_reason"]).encode("utf-8"))
        return _display_content(encode_tool_public_json(read_accepted_tool_business_value(connection, result)),
                                media_type="application/vnd.pulsara.tool-result+json")
    parts = read_content_parts(connection, session_id=str(row["session_id"]), **owner, **limits)
    if (queue and row["input_origin"] == "CELL_OUTPUT") or (
        not queue and row["entry_kind"] == "TERMINAL_OBSERVATION"
    ):
        from pulsara_agent.conversation_kernel.prompt_content import PROMPT_BODY_MEDIA_TYPE
        body_parts = []
        for part in parts:
            if part.type == 'text':
                body_parts.append({'type':'text','text':part.value})
            elif part.type == 'image':
                image = connection.execute('SELECT logical_digest,logical_size,media_type,width,height FROM pulsara_v3.blobs WHERE id=%s',
                                           (part.value['image_ref'],)).fetchone()
                body_parts.append({'type':'image','image_ref':part.value['image_ref'], 'digest':image['logical_digest'],
                    'encoded_bytes':int(image['logical_size']), 'media_type':image['media_type'],
                    'width':int(image['width']), 'height':int(image['height'])})
            else:
                raise ValueError('Cell output requires ordered text/image content')
        body = {'parts':body_parts}
        return _display_content(
            json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("utf-8"),
            media_type=PROMPT_BODY_MEDIA_TYPE,
        )
    if queue or row["entry_kind"] in {"USER_MESSAGE", "USER_STEER"}:
        from pulsara_agent.conversation_kernel.prompt_storage import content_parts_to_prompt
        from pulsara_agent.conversation_kernel.prompt_content import PROMPT_BODY_MEDIA_TYPE
        return _display_content(content_parts_to_prompt(connection, parts).body, media_type=PROMPT_BODY_MEDIA_TYPE)
    if any(part.type != "text" for part in parts):
        raise ValueError("control entry requires textual display content")
    return _display_content("".join(part.value for part in parts).encode("utf-8"))


def _content_reference(row: Mapping[str, object]) -> wire.CanonicalContentReference:
    content = row["inline_content"]
    inline = content is not None and len(content) <= MAXIMUM_REASONING_INLINE_BYTES
    return wire.CanonicalContentReference(
        kind=wire.INLINE if inline else wire.CANONICAL_BLOB,
        inline_content=bytes(content) if inline else b"",
        digest=str(row["content_digest"]), size=int(row["content_size"]),
        media_type=str(row["content_media_type"]), codec=str(row["content_codec"]),
    )


def _reasoning_content_reference(content: bytes) -> wire.CanonicalContentReference:
    inline = len(content) <= MAXIMUM_REASONING_INLINE_BYTES
    return wire.CanonicalContentReference(
        kind=wire.INLINE if inline else wire.CANONICAL_BLOB,
        inline_content=content if inline else b"",
        digest="sha256:" + sha256(content).hexdigest(),
        size=len(content),
        media_type="text/plain",
        codec="utf-8",
    )


def _event_subject(event: Mapping[str, object]) -> tuple[str, str]:
    present = tuple(
        (key, str(event[key]))
        for key in (
            "subject_turn_id",
            "subject_entry_id",
            "subject_tool_attempt_id",
            "subject_queue_item_id",
            "subject_interaction_decision_id",
            "subject_context_binding_revision_id",
            "subject_plan_workflow_id",
            "subject_plan_interaction_id",
        )
        if event.get(key) is not None
    )
    if len(present) != 1:
        raise RuntimeError("committed event subject union is corrupt")
    return present[0]


def _fingerprint(namespace: str, message: Message) -> str:
    clone = type(message)()
    clone.CopyFrom(message)
    field = clone.DESCRIPTOR.fields_by_name.get("snapshot_fingerprint")
    if field is not None:
        setattr(clone, field.name, "")
    return (
        "sha256:"
        + sha256(
            namespace.encode() + b"\0" + clone.SerializeToString(deterministic=True)
        ).hexdigest()
    )


__all__ = [
    "CanonicalObservationBatch",
    "CanonicalProtocolGap",
    "CanonicalProtocolReader",
    "CanonicalProtocolResourceExhausted",
    "COMMITTED_PROJECTION_BRANCH_BY_TYPE",
    "MAXIMUM_CONTROL_ITEMS",
    "MAXIMUM_OBSERVATION_BYTES",
    "MAXIMUM_OBSERVATION_EVENTS",
    "MAXIMUM_HISTORY_PAGE_BYTES",
    "MAXIMUM_SNAPSHOT_BYTES",
    "MAXIMUM_SNAPSHOT_ENTRIES",
    "MAXIMUM_TOOL_ARGUMENT_PREVIEW_BYTES",
]


def _session_scope(connection, session_id: str) -> str:
    row = connection.execute("SELECT root_session_id FROM pulsara_v3.sessions WHERE id=%s", (session_id,)).fetchone()
    if row is None:
        raise KeyError(session_id)
    return "ROOT" if row["root_session_id"] is None else "SUBAGENT"


def _reasoning_ids(entry_id: str, reasoning: object) -> tuple[str, ...]:
    ids = tuple(derive_id("reasoning-block", "provider-reasoning", entry_id, str(i))
                for i, _ in enumerate(reasoning))
    if len(set(ids)) != len(ids):
        raise ConversationKernelConflict("reasoning block identity collision")
    return ids
