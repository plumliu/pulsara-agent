"""Process-local browser generations over Terminal Protocol v3."""

from __future__ import annotations

from pulsara_agent.identity import random_id

from pulsara_agent.llm.input import annotation_from_value
from pulsara_agent.workspace_identity import WorkspaceUnavailable, observe_workspace, require_workspace

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from google.protobuf.json_format import MessageToDict, ParseDict, ParseError
from google.protobuf.message import Message

from pulsara_agent.terminal_protocol.generated_v3 import (
    terminal_kernel_v3_pb2 as wire,
)
from pulsara_agent.primitives.plan_workflow import (
    MAXIMUM_PLAN_CHUNK_BYTES,
    MINIMUM_PLAN_CHUNK_BYTES,
)
from pulsara_agent.terminal_protocol.canonical_v3 import (
    MAXIMUM_CONTROL_ITEMS, browser_history_uint64, browser_tool_output_request,
)
from pulsara_agent.terminal_protocol.v3_gateway import (
    MAXIMUM_OBSERVATION_EVENTS,
    MAXIMUM_OBSERVATION_WAIT_MS,
    TerminalKernelProtocolServer,
)
from pulsara_agent.desktop_app.protocol_client import (
    BrowserRuntimeConnection,
    ProtocolBridgeError,
    ProtocolTransportClosed,
)
from pulsara_agent.desktop_app.session_controller import (
    LocalSessionController,
    NoOldHostReadyToResume,
    OldHostCloseFull,
    OldHostCloseQuarantined,
    PreparedRawCloseOperation,
    SessionRetirementOperation,
    RuntimeReopenOperation,
)
from pulsara_agent.desktop_app.file_preview import FilePreviews, expired, local_path, open_preview
from pathlib import Path

from pulsara_agent.primitives.context import thaw_json
from pulsara_agent.conversation_kernel.repository import ConversationKernelConflict
from pulsara_agent.conversation_kernel.host import SessionControlRejected


_BROWSER_DETACH_SEAL = object()


@dataclass(frozen=True, slots=True, init=False)
class BrowserSessionDetachToken:
    session_id: str
    detach_nonce: str
    _operation: RuntimeReopenOperation | PreparedRawCloseOperation | SessionRetirementOperation
    _owner: "RendererBridge"
    _gate: object
    _settled: bool

    def __init__(
        self,
        *,
        session_id: str,
        detach_nonce: str,
        operation: RuntimeReopenOperation | PreparedRawCloseOperation | SessionRetirementOperation,
        gate: object,
        owner: "RendererBridge",
        _seal: object,
    ) -> None:
        if (
            _seal is not _BROWSER_DETACH_SEAL
            or operation.session_id != session_id
            or not detach_nonce
        ):
            raise TypeError("browser detach token is bridge-issued")
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "detach_nonce", detach_nonce)
        object.__setattr__(self, "_operation", operation)
        object.__setattr__(self, "_owner", owner)
        object.__setattr__(self, "_gate", gate)
        object.__setattr__(self, "_settled", False)

    def _consume(self, owner: "RendererBridge") -> None:
        if self._owner is not owner or self._settled:
            raise RuntimeError("browser detach token is stale")
        object.__setattr__(self, "_settled", True)


@dataclass(frozen=True, slots=True)
class BridgeDetachNotStarted:
    reason: str


@dataclass(frozen=True, slots=True)
class BridgeDetachFull:
    token: BrowserSessionDetachToken


@dataclass(frozen=True, slots=True)
class BridgeDetachFailed:
    token: BrowserSessionDetachToken
    error: str


BridgeDetachOutcome = BridgeDetachNotStarted | BridgeDetachFull | BridgeDetachFailed


@dataclass(frozen=True, slots=True, init=False)
class BridgeSettlementFull:
    session_id: str
    _operation: RuntimeReopenOperation | PreparedRawCloseOperation | SessionRetirementOperation
    _owner: "RendererBridge"

    def __init__(
        self,
        *,
        token: BrowserSessionDetachToken,
        owner: "RendererBridge",
        _seal: object,
    ) -> None:
        if _seal is not _BROWSER_DETACH_SEAL or token._owner is not owner:
            raise TypeError("browser settlement is bridge-issued")
        object.__setattr__(self, "session_id", token.session_id)
        object.__setattr__(self, "_operation", token._operation)
        object.__setattr__(self, "_owner", owner)


@dataclass(frozen=True, slots=True)
class BridgeSettlementFailed:
    token: BrowserSessionDetachToken
    error: str


def protobuf_json(message: Message) -> dict[str, object]:
    """Render exact proto names/enums without inventing a second schema."""

    value = MessageToDict(
        message,
        preserving_proto_field_name=True,
        use_integers_for_enums=False,
    )
    if not isinstance(value, dict):
        raise RuntimeError("Protocol-v3 JSON projection lost its object shape")
    if (message.DESCRIPTOR.full_name == "pulsara.terminal.v3.ServerFrame"
            and message.HasField("observation")):
        value["observation"].setdefault("provider_retry", None)
    return value


class RendererBridge:
    """Own browser connection replacement and route attached operations."""

    def __init__(
        self,
        *,
        sessions: LocalSessionController,
        protocol_server: TerminalKernelProtocolServer,
    ) -> None:
        self.sessions = sessions
        self.protocol_server = protocol_server
        self._connections: dict[str, BrowserRuntimeConnection] = {}
        self.file_previews = FilePreviews()
        self._controller_by_session: dict[str, str] = {}
        self._browser_instance_by_connection: dict[str, str] = {}
        self._agent_reader_targets: dict[str, tuple[str, str, str]] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_gate_users: dict[str, int] = {}
        self._quarantined_sessions: set[str] = set()
        self._next_generation = 0
        self._lock = asyncio.Lock()
        self._closing = False
        self._close_task: asyncio.Task[None] | None = None

    @asynccontextmanager
    async def _session_gate(self, session_id: str, *, detach_only: bool = False):
        async with self._lock:
            if not detach_only:
                if self._closing:
                    raise RuntimeError("Desktop application is draining")
                if session_id in self._quarantined_sessions:
                    raise RuntimeError("browser Session gate is quarantined")
            session_lock = self._session_locks.setdefault(session_id, asyncio.Lock())
            self._session_gate_users[session_id] = (
                self._session_gate_users.get(session_id, 0) + 1
            )
        try:
            async with session_lock:
                yield
        finally:
            async def release_gate():
                async with self._lock:
                    remaining = self._session_gate_users[session_id] - 1
                    if remaining > 0:
                        self._session_gate_users[session_id] = remaining
                    else:
                        del self._session_gate_users[session_id]
                        del self._session_locks[session_id]
            cleanup = asyncio.create_task(release_gate())
            cancelled = None
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as error:
                    cancelled = cancelled or error
            cleanup.result()
            if cancelled is not None:
                raise cancelled

    async def connect(
        self,
        session_id: str,
        *,
        browser_instance_id: str,
        takeover: bool = False,
        reopen_tab: bool = True,
    ) -> dict[str, object]:
        async with self.open_connection(
            session_id, browser_instance_id=browser_instance_id,
            takeover=takeover, reopen_tab=reopen_tab,
        ) as payload:
            return payload

    @asynccontextmanager
    async def open_connection(
        self,
        session_id: str,
        *,
        browser_instance_id: str,
        takeover: bool = False,
        reopen_tab: bool = True,
    ) -> AsyncIterator[dict[str, object]]:
        """Own the exact published attachment until its response is constructed."""
        published: list[BrowserRuntimeConnection] = []
        try:
            yield await self._connect(
                session_id, browser_instance_id=browser_instance_id,
                takeover=takeover, reopen_tab=reopen_tab, published=published,
            )
        except BaseException:
            if published:
                await self.disconnect_abandoned(published[0])
            raise

    async def _connect(
        self,
        session_id: str,
        *,
        browser_instance_id: str,
        takeover: bool,
        reopen_tab: bool,
        published: list[BrowserRuntimeConnection],
    ) -> dict[str, object]:
        if not session_id:
            raise ValueError("session_id is required")
        if not browser_instance_id:
            raise ValueError("browser_instance_id is required")
        # A close owns the browser gate until physical detach settles. History
        # has no attachment or execution admission, so it can remain readable
        # while that same close owner is still joining work.
        if await self.sessions.runtime_closing(session_id):
            return {"view": "history", "session_id": session_id,
                    "runtime_closing": True,
                    "runtime_close_failed": self.sessions.lazy_close_failed(session_id),
                    "workspace_availability": await self.sessions.workspace_availability(session_id),
                    "snapshot": protobuf_json(await self.sessions.history_snapshot(session_id))}
        async with self._session_gate(session_id):
            if reopen_tab:
                self.sessions.reopen_tab(session_id)
            old: BrowserRuntimeConnection | None = None
            async with self._lock:
                controller_id = self._controller_by_session.get(session_id)
                if controller_id is not None and controller_id not in self._connections:
                    self._controller_by_session.pop(session_id, None)
                    self._browser_instance_by_connection.pop(controller_id, None)
                    controller_id = None
                same_browser_instance = (
                    controller_id is not None
                    and self._browser_instance_by_connection.get(controller_id)
                    == browser_instance_id
                )
                if controller_id is not None and (takeover or same_browser_instance):
                    self._controller_by_session.pop(session_id, None)
                    old = self._connections.pop(controller_id, None)
                    self._browser_instance_by_connection.pop(controller_id, None)
                    controller_id = None
                role = "controller" if controller_id is None else "observer"
            if old is not None:
                self.file_previews.revoke(old.connection_id)
                try:
                    await old.aclose()
                except asyncio.CancelledError:
                    # Keep this gate until the retired controller yields its Host role.
                    await self.disconnect_abandoned(old)
                    raise

            try:
                handle = await self.sessions.resume_session(session_id)
            except SessionControlRejected:
                if not await self.sessions.runtime_closing(session_id):
                    raise
                await self._disconnect_session_under_gate(session_id)
                return {"view": "history", "session_id": session_id,
                        "runtime_closing": True,
                        "runtime_close_failed": self.sessions.lazy_close_failed(session_id),
                        "workspace_availability": await self.sessions.workspace_availability(session_id),
                        "snapshot": protobuf_json(await self.sessions.history_snapshot(session_id))}
            except WorkspaceUnavailable as exc:
                # There is no Host/attachment to observe or take over. Expired
                # browser roles cannot survive this cold, scoped read boundary.
                await self._disconnect_session_under_gate(session_id)
                return {"view": "history", "session_id": session_id,
                        "workspace_availability": exc.observation.to_dict(),
                        "snapshot": protobuf_json(await self.sessions.history_snapshot(session_id))}

            async with self._lock:
                if self._closing:
                    raise RuntimeError("Desktop application is draining")
                self._next_generation += 1
                generation = self._next_generation
            initial_reading_page = reopen_tab and not takeover and old is None
            try:
                connection = await BrowserRuntimeConnection.open(
                    server=self.protocol_server,
                    session_id=handle.session_id,
                    host_session_id=handle.host_session_id,
                    generation=generation,
                    role=role,
                    initial_reading_page=initial_reading_page,
                )
            except ProtocolBridgeError as exc:
                if (
                    role != "controller"
                    or exc.code != "CONTROLLER_UNAVAILABLE"
                    or (old is not None and takeover)
                ):
                    raise
                role = "observer"
                connection = await BrowserRuntimeConnection.open(
                    server=self.protocol_server,
                    session_id=handle.session_id,
                    host_session_id=handle.host_session_id,
                    generation=generation,
                    role=role,
                    initial_reading_page=initial_reading_page,
                )
            try:
                async with self._lock:
                    if self._closing:
                        raise RuntimeError("Desktop application is draining")
                    if connection.connection_id in self._connections:
                        raise RuntimeError("IDENTITY_CONFLICT: browser transport is already published")
                    self._connections[connection.connection_id] = connection
                    self._browser_instance_by_connection[connection.connection_id] = (
                        browser_instance_id
                    )
                    if role == "controller":
                        self._controller_by_session[session_id] = (
                            connection.connection_id
                        )
                    published.append(connection)
            except BaseException:
                await connection.aclose()
                raise
            return {
                **self._connection_payload(connection),
                # The restored owner supplies the exact root. Observe it
                # after attachment setup without a second canonical read.
                "workspace_availability": observe_workspace(
                    handle.session.workspace.workspace_root
                ).to_dict(),
            }

    async def open_agent_reader(self, root_session_id: str, agent_session_id: str,
                                *, browser_instance_id: str) -> dict[str, object]:
        published = []
        try:
            return await self._open_agent_reader(root_session_id, agent_session_id,
                browser_instance_id=browser_instance_id, published=published)
        except BaseException:
            if published:
                await self.disconnect_abandoned(published[0])
            raise

    async def _open_agent_reader(self, root_session_id: str, agent_session_id: str,
                                 *, browser_instance_id: str, published: list[BrowserRuntimeConnection]) -> dict[str, object]:
        if not browser_instance_id:
            raise ValueError("browser_instance_id is required")
        async with self._session_gate(agent_session_id):
            await self.sessions.authorize_agent_reader(root_session_id, agent_session_id)
            target = (browser_instance_id, root_session_id, agent_session_id)
            async with self._lock:
                previous = [identity for identity, value in self._agent_reader_targets.items() if value == target]
            for identity in previous:
                await self.disconnect(identity)
            core = self.sessions.core
            live = core._live_agent_session(agent_session_id)
            if live is None or live.root_session_id != root_session_id:
                snapshot = await self.sessions.history_snapshot(agent_session_id)
                await self.sessions.authorize_agent_reader(root_session_id, agent_session_id)
                return {"view": "history", "session_id": agent_session_id,
                        "snapshot": protobuf_json(snapshot),
                        "workspace_availability": await self.sessions.workspace_availability(root_session_id)}
            async with self._lock:
                if self._closing:
                    raise RuntimeError("Desktop application is draining")
                self._next_generation += 1
                generation = self._next_generation
            connection = await BrowserRuntimeConnection.open(
                server=self.protocol_server, session_id=agent_session_id,
                host_session_id=live.host_session_id, generation=generation, role="observer")
            connection._agent_reader_target = target
            try:
                await self.sessions.authorize_agent_reader(root_session_id, agent_session_id)
                if core._live_agent_session(agent_session_id) is not live:
                    raise ProtocolTransportClosed()
                async with self._lock:
                    if self._closing:
                        raise RuntimeError("Desktop application is draining")
                    self._connections[connection.connection_id] = connection
                    self._agent_reader_targets[connection.connection_id] = target
                    self._browser_instance_by_connection[connection.connection_id] = browser_instance_id
                    published.append(connection)
                return {"view": "live", **self._connection_payload(connection),
                        "host_session_id": live.host_session_id,
                        "workspace_availability": observe_workspace(live.workspace.workspace_root).to_dict()}
            except BaseException:
                await connection.aclose()
                raise

    async def disconnect_abandoned(self, original: BrowserRuntimeConnection) -> None:
        async def close_original():
            # A takeover, explicit detach or shutdown can already own physical close.
            # Join that exact owner even after its registry entry has disappeared.
            if self._connections.get(original.connection_id) is not original:
                await original.aclose()
                return
            async with self._session_gate(original.session_id, detach_only=True):
                await self.disconnect(original.connection_id, original=original)

        cleanup = asyncio.create_task(close_original())
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                pass
        cleanup.result()

    async def disconnect(
        self, connection_id: str, *, original: BrowserRuntimeConnection | None = None,
    ) -> None:
        async with self._lock:
            connection = self._connections.get(connection_id)
            if original is None or connection is original:
                self.file_previews.revoke(connection_id)
                self._connections.pop(connection_id, None)
                self._agent_reader_targets.pop(connection_id, None)
                self._browser_instance_by_connection.pop(connection_id, None)
                if (
                    connection is not None
                    and self._controller_by_session.get(connection.session_id)
                    == connection_id
                ):
                    self._controller_by_session.pop(connection.session_id, None)
        closing = original if original is not None else connection
        if closing is not None:
            await closing.aclose()

    async def disconnect_session(self, session_id: str) -> None:
        async with self._session_gate(session_id):
            await self._disconnect_session_under_gate(session_id)

    async def _disconnect_session_under_gate(self, session_id: str) -> None:
        async with self._lock:
            ids = tuple(
                connection_id
                for connection_id, connection in self._connections.items()
                if connection.session_id == session_id
            )
        for connection_id in ids:
            await self.disconnect(connection_id)

    async def detach_session_for_runtime_reopen(
        self, operation: RuntimeReopenOperation
    ) -> BridgeDetachOutcome:
        return await self._detach_session_for_operation(
            operation,
            confirm=lambda: self.sessions.confirm_runtime_reopen_operation(operation),
        )

    async def detach_session_for_retirement(self, operation: SessionRetirementOperation) -> BridgeDetachOutcome:
        return await self._detach_session_for_operation(
            operation, confirm=lambda: self.sessions.confirm_session_retirement_operation(operation),
        )

    async def settle_session_retirement_detach(self, token, *, close_full: bool):
        return await self.settle_raw_close_detach(token, close_full=close_full)

    async def detach_session_for_raw_close(
        self, operation: PreparedRawCloseOperation
    ) -> BridgeDetachOutcome:
        return await self._detach_session_for_operation(
            operation,
            confirm=lambda: self.sessions.confirm_raw_close_operation(operation),
        )

    async def _detach_session_for_operation(
        self,
        operation: RuntimeReopenOperation | PreparedRawCloseOperation | SessionRetirementOperation,
        *,
        confirm,
    ) -> BridgeDetachOutcome:
        """Detach all exact Session connections behind the shared connect gate."""

        gate = self._session_gate(operation.session_id)
        try:
            await gate.__aenter__()
        except BaseException as exc:
            return BridgeDetachNotStarted(str(exc))
        try:
            await confirm()
        except BaseException as exc:
            await gate.__aexit__(None, None, None)
            return BridgeDetachNotStarted(str(exc))

        token = BrowserSessionDetachToken(
            session_id=operation.session_id,
            detach_nonce=random_id("request"),
            operation=operation,
            gate=gate,
            owner=self,
            _seal=_BROWSER_DETACH_SEAL,
        )
        async with self._lock:
            connections = tuple(
                connection
                for connection in self._connections.values()
                if connection.session_id == operation.session_id
            )
            for connection in connections:
                self.file_previews.revoke(connection.connection_id)
                self._connections.pop(connection.connection_id, None)
                self._agent_reader_targets.pop(connection.connection_id, None)
                self._browser_instance_by_connection.pop(connection.connection_id, None)
                if (
                    self._controller_by_session.get(operation.session_id)
                    == connection.connection_id
                ):
                    self._controller_by_session.pop(operation.session_id, None)
        errors: list[str] = []
        for connection in connections:
            try:
                await connection.aclose()
            except BaseException as exc:
                errors.append(type(exc).__name__)
        if errors:
            await self._quarantine_detach(operation.session_id)
            return BridgeDetachFailed(token, ",".join(errors))
        return BridgeDetachFull(token)

    async def settle_runtime_reopen_detach(
        self,
        token: BrowserSessionDetachToken,
        host_outcome: object,
    ) -> BridgeSettlementFull | BridgeSettlementFailed:
        if (
            token._operation.session_id != token.session_id
            or getattr(host_outcome, "operation", None) is not token._operation
        ):
            return await self._settle_detach_quarantined(
                token, "Host outcome lost exact detach operation binding"
            )
        if isinstance(host_outcome, OldHostCloseQuarantined):
            return await self._settle_detach_quarantined(
                token, "old Host close is quarantined"
            )
        if not isinstance(host_outcome, (OldHostCloseFull, NoOldHostReadyToResume)):
            return await self._settle_detach_quarantined(
                token, "Host outcome is outside the runtime-reopen closed union"
            )
        return await self._settle_detach_full(token)

    async def settle_runtime_reopen_abort(
        self, token: BrowserSessionDetachToken
    ) -> BridgeSettlementFull | BridgeSettlementFailed:
        return await self._settle_detach_full(token)

    async def settle_raw_close_detach(
        self, token: BrowserSessionDetachToken, *, close_full: bool
    ) -> BridgeSettlementFull | BridgeSettlementFailed:
        if not close_full:
            return await self._settle_detach_quarantined(
                token, "raw Session close is quarantined"
            )
        return await self._settle_detach_full(token)

    async def quarantine_detach_failure(
        self, token: BrowserSessionDetachToken, *, error: str
    ) -> BridgeSettlementFailed:
        return await self._settle_detach_quarantined(token, error)

    async def _settle_detach_full(
        self, token: BrowserSessionDetachToken
    ) -> BridgeSettlementFull | BridgeSettlementFailed:
        try:
            token._consume(self)
            await token._gate.__aexit__(None, None, None)
        except BaseException as exc:
            await self._quarantine_detach(token.session_id)
            return BridgeSettlementFailed(token, type(exc).__name__)
        return BridgeSettlementFull(token=token, owner=self, _seal=_BROWSER_DETACH_SEAL)

    async def _settle_detach_quarantined(
        self, token: BrowserSessionDetachToken, error: str
    ) -> BridgeSettlementFailed:
        await self._quarantine_detach(token.session_id)
        if not token._settled:
            token._consume(self)
            try:
                await token._gate.__aexit__(None, None, None)
            except BaseException as exc:
                error = f"{error};{type(exc).__name__}"
        return BridgeSettlementFailed(token, error)

    async def _quarantine_detach(self, session_id: str) -> None:
        async with self._lock:
            self._quarantined_sessions.add(session_id)

    async def open_file_preview(self, connection_id: str, path: str, base_token: str | None, reading_root: str | None = None, *, resources_only: bool = False):
        connection = await self._connection(connection_id)
        async with self._lock:
            if self._connections.get(connection_id) is not connection:
                raise expired()
            previous = self.file_previews.current(connection_id, base_token, check_content=False) if base_token else None
            base = previous.path.parent if previous else None
            root = previous.reading_root if previous else (local_path(Path(reading_root).as_uri(), Path("/")) if reading_root else None)
            operation = object()
            self.file_previews.pending[operation] = connection_id
        item = None
        try:
            if base is None:
                summary = await self.sessions.core.read_resumable_session(
                    connection.session_id, memory_domain_id=self.sessions.memory_domain_id,
                )
                if summary is None:
                    raise expired()
                base = Path(summary.workspace_root)
            target = local_path(path, base)
            if resources_only and root is None and target.is_relative_to(base):
                root = base
            task = asyncio.create_task(asyncio.to_thread(open_preview, connection_id, target, root, resources_only=resources_only))
            try:
                item = await asyncio.shield(task)
            except asyncio.CancelledError:
                # The OS open still owns its result when the HTTP request disappears.
                def discard(done):
                    if not done.cancelled() and done.exception() is None:
                        done.result().close()
                task.add_done_callback(discard)
                raise
            async with self._lock:
                if (self._connections.get(connection_id) is not connection or not connection.is_open
                        or self.file_previews.pending.get(operation) != connection_id or self._closing):
                    raise expired()
                self.file_previews.pending.pop(operation, None)
                self.file_previews.slots.setdefault(connection_id, {})[item.token] = item
                return item.metadata()
        except BaseException:
            if self.file_previews.pending.get(operation) == connection_id:
                self.file_previews.pending.pop(operation, None)
            if item is not None:
                item.close()
            raise

    async def require_file_preview(self, connection_id: str, token: str, *, check_content=True):
        await self._connection(connection_id)
        return self.file_previews.current(connection_id, token, check_content=check_content)

    async def read_file_preview(self, token: str):
        item = self.file_previews.by_token(token)
        await self._connection(item.connection_id)
        return self.file_previews.current(item.connection_id, token)

    async def require_chat_controller(
        self, connection_id: str, generation: int, *, session_id: str | None = None,
        require_directory: bool = True,
    ) -> BrowserRuntimeConnection:
        await self._require_browser_controller(connection_id, generation)
        connection = await self._connection(connection_id)
        if session_id is not None and connection.session_id != session_id:
            raise ProtocolBridgeError("CHAT_SESSION_CONFLICT", "当前窗口与目标会话不一致。")
        if require_directory:
            availability = await self.sessions.workspace_availability(connection.session_id)
            require_workspace(availability["path"])
        async with self.sessions._lock:
            if self.sessions._operations.get(connection.session_id) is not None:
                raise ProtocolBridgeError("SESSION_CONTROL_BUSY", "会话正在处理另一项操作。")
        # The completed original browser-owner check is the action admission
        # point. Directory/database reads above can yield to a takeover.
        await self._require_browser_controller(connection_id, generation)
        return connection

    async def close_tab(
        self, session_id: str, connection_id: str, generation: int, *,
        confirmed_forms: frozenset[str], confirmed_other_clients: bool,
    ) -> dict[str, object]:
        async with self._session_gate(session_id):
            connection = await self._connection(connection_id)
            if (connection.session_id != session_id or connection.generation != generation
                    or connection_id in self._agent_reader_targets):
                raise ProtocolBridgeError("STALE_ATTACHMENT", "连接已改变，请重新关闭会话。")
            host = await self.sessions.require_tab_close_host(session_id, connection.host_session_id)
            own = frozenset((connection.hello.attachment_id, connection.live_hello.attachment_id))
            other_clients = False

            def can_disconnect() -> bool:
                nonlocal other_clients
                if self._connections.get(connection_id) is not connection or not connection.is_open:
                    raise ProtocolBridgeError("STALE_ATTACHMENT", "连接已改变，请重新关闭会话。")
                other_clients = self.protocol_server.has_session_attachments(host, excluding=own)
                return not other_clients or confirmed_other_clients

            remaining = await host.close_tab_attachment(
                connection.hello.attachment_id, confirmed_forms=confirmed_forms, can_disconnect=can_disconnect,
            )
            if remaining is not None:
                form_ids, visible = remaining
                return {"status": "confirmation_required", "form_ids": list(form_ids),
                        "visible_form": visible, "other_clients": other_clients}
            self.sessions.defer_tab_unload(
                host, has_connections=lambda: self.protocol_server.has_session_attachments(
                    host, include_children=True, include_pending=True,
                ),
                browser_gate_busy=lambda: session_id in self._session_gate_users,
            )
            await self.disconnect(connection_id)
        self.sessions.attachment_closed(host)
        return {"status": "closed"}

    async def restore_workspace(self, session_id: str, connection_id: str | None, generation: int):
        async with self._session_gate(session_id):
            async with self._lock:
                controller = self._controller_by_session.get(session_id)
            if controller is not None or connection_id is not None:
                if connection_id is None:
                    raise ProtocolBridgeError("CHAT_CONTROLLER_REQUIRED", "请先在此窗口继续。")
                await self.require_chat_controller(connection_id, generation, session_id=session_id, require_directory=False)
            await self.sessions.restore_missing_workspace(session_id)
            return await self.sessions.workspace_availability(session_id)

    async def _require_browser_controller(self, connection_id: str, generation: int) -> None:
        if not connection_id:
            raise ProtocolBridgeError("CHAT_CONTROLLER_REQUIRED", "当前窗口没有会话控制权，请重新连接。")
        connection = await self._connection(connection_id)
        async with self._lock:
            if (self._closing or not connection.is_open
                    or self._connections.get(connection_id) is not connection
                    or connection.role != "controller"
                    or connection.generation != generation
                    or self._controller_by_session.get(connection.session_id) != connection_id
                    or connection.session_id in self._quarantined_sessions):
                raise ProtocolBridgeError("CHAT_CONTROLLER_REQUIRED", "当前窗口没有会话控制权，请重新连接。")
    async def require_import_controller(self, connection_id: str, generation: int) -> None:
        await self.require_chat_controller(connection_id, generation)

    async def snapshot(self, connection_id: str) -> dict[str, object]:
        connection = await self._connection(connection_id)
        frame = await connection.controller.request(
            "snapshot",
            wire.SnapshotRequest(
                maximum_entries=256,
                maximum_control_items=MAXIMUM_CONTROL_ITEMS,
            ),
        )
        return await self._reader_reply(connection_id, connection, frame)

    async def history(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        cursor = body.get("cursor")
        if not isinstance(cursor, dict):
            raise ValueError("history cursor is required")
        try:
            # This is the snapshot's protobuf JSON cursor, including uint64
            # strings and optional event-cut presence (an explicit zero counts).
            parsed_cursor = ParseDict(cursor, wire.HistoryCursor())
        except ParseError as exc:
            raise ValueError("history cursor is invalid") from exc
        request = wire.HistoryPageRequest(
            cursor=parsed_cursor,
            maximum_entries=_bounded_uint(
                body.get("maximum_entries", 128),
                "maximum_entries",
                minimum=1,
                maximum=256,
            ),
            maximum_serialized_bytes=_bounded_uint(
                body.get("maximum_serialized_bytes", 2 << 20),
                "maximum_serialized_bytes",
                minimum=1024,
                maximum=8 << 20,
            ),
        )
        return await self._reader_reply(connection_id, connection,
            await connection.controller.request("history_page", request))

    async def observe(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ObserveRequest(
            after_event_sequence=browser_history_uint64(
                body.get("after_event_sequence", 0), "after_event_sequence"
            ),
            live_owner_epoch=_uint(body.get("live_owner_epoch", 0), "live_owner_epoch"),
            after_live_revision=_uint(
                body.get("after_live_revision", 0), "after_live_revision"
            ),
            maximum_events=_bounded_uint(
                body.get("maximum_events", 128),
                "maximum_events",
                minimum=1,
                maximum=MAXIMUM_OBSERVATION_EVENTS,
            ),
            maximum_bytes=_bounded_uint(
                body.get("maximum_bytes", 2 << 20),
                "maximum_bytes",
                minimum=1024,
                maximum=8 << 20,
            ),
            wait_ms=_bounded_uint(
                body.get("wait_ms", min(2_000, MAXIMUM_OBSERVATION_WAIT_MS)),
                "wait_ms",
                minimum=0,
                maximum=MAXIMUM_OBSERVATION_WAIT_MS,
            ),
            live_control_owner_epoch=_uint(
                body.get("live_control_owner_epoch", 0),
                "live_control_owner_epoch",
            ),
            after_live_control_revision=_uint(
                body.get("after_live_control_revision", 0),
                "after_live_control_revision",
            ),
        )
        return await self._reader_reply(connection_id, connection,
            await connection.observer.request("observe", request))

    async def live_control_snapshot(self, connection_id: str) -> dict[str, object]:
        connection = await self._connection(connection_id)
        return await self._reader_reply(connection_id, connection,
            await connection.observer.request("live_control_snapshot", wire.LiveControlSnapshotRequest()))

    async def command(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        allowed_fields = {
            "command_id",
            "command_kind",
            "client_submission_id",
            "target_turn_id",
            "target_queue_item_id",
            "requested_permission_mode",
            "target_plan_workflow_id",
            "expected_plan_workflow_revision",
            "expected_session_id",
            "expected_host_session_id",
            "control_admission_deadline_ms",
            "target_process_id",
            "target_cell_id",
            "target_compaction_command_id",
            "prompt_content",
        }
        if set(body) - allowed_fields:
            raise ValueError("command contains an unexpected field")
        connection = await self._connection(connection_id)
        command_id = _required_string(body, "command_id")
        kind_name = _required_string(body, "command_kind")
        kind = _enum_value(
            kind_name,
            allowed={
                "SUBMIT_PROMPT",
                "STEER_ACTIVE_TURN",
                "STOP_ACTIVE_TURN",
                "STOP_CONTEXT_COMPACTION",
                "STOP_CODE_MODE_CELL",
                "DETACH",
                "CLOSE_SESSION",
                "CANCEL_QUEUED_PROMPT",
                "STEER_QUEUED_PROMPT",
                "ENTER_PLAN",
                "CANCEL_PLAN",
                "FORCE_EXIT_PLAN",
                "COMPACT_CONTEXT",
                "TERMINATE_BACKGROUND_PROCESS",
            },
        )
        permission_name = str(
            body.get("requested_permission_mode", "PERMISSION_MODE_UNSPECIFIED")
        )
        permission = _enum_value(
            permission_name,
            allowed={
                "PERMISSION_MODE_UNSPECIFIED",
                "PERMISSION_MODE_ACCEPT_EDITS",
                "PERMISSION_MODE_READ_ONLY",
                "PERMISSION_MODE_ASK_PERMISSIONS",
                "PERMISSION_MODE_BYPASS_PERMISSIONS",
            },
        )
        request = wire.CommandRequest(
            command_id=command_id,
            command_kind=kind,
            client_submission_id=str(
                body.get(
                    "client_submission_id",
                    ""
                    if kind_name
                    in {
                        "STOP_ACTIVE_TURN",
                        "STOP_CONTEXT_COMPACTION",
                        "STOP_CODE_MODE_CELL",
                        "TERMINATE_BACKGROUND_PROCESS",
                    }
                    else command_id,
                )
            ),
            target_turn_id=str(body.get("target_turn_id", "")),
            target_queue_item_id=str(body.get("target_queue_item_id", "")),
            requested_permission_mode=permission,
            target_plan_workflow_id=str(body.get("target_plan_workflow_id", "")),
            expected_plan_workflow_revision=_uint(
                body.get("expected_plan_workflow_revision", 0),
                "expected_plan_workflow_revision",
            ),
            expected_session_id=str(body.get("expected_session_id", "")),
            expected_host_session_id=str(body.get("expected_host_session_id", "")),
            target_process_id=str(body.get("target_process_id", "")),
            target_cell_id=str(body.get("target_cell_id", "")),
            target_compaction_command_id=str(body.get("target_compaction_command_id", "")),
            control_admission_deadline_ms=_uint(
                body.get("control_admission_deadline_ms", 0),
                "control_admission_deadline_ms",
            ),
        )
        if "prompt_content" in body:
            request.prompt_content.CopyFrom(
                _prompt_content_from_json(body["prompt_content"])
            )
        return protobuf_json(await connection.controller.request("command", request))

    async def query_command(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.QueryCommandRequest(
            command_id=_required_string(body, "command_id")
        )
        expected = body.get("expected_control")
        if expected is not None:
            if not isinstance(expected, dict):
                raise ValueError("expected_control must be an object")
            operation = _enum_value(
                _required_string(expected, "operation"),
                allowed={
                    "USER_CONTROL_STOP_ACTIVE_TURN",
                    "USER_CONTROL_STOP_CONTEXT_COMPACTION",
                    "USER_CONTROL_STOP_CODE_MODE_CELL",
                    "USER_CONTROL_TERMINATE_BACKGROUND_PROCESS",
                },
            )
            kind = _enum_value(
                _required_string(expected, "target_kind"),
                allowed={
                    "USER_CONTROL_ROOT_TURN",
                    "USER_CONTROL_MANUAL_COMPACTION",
                    "USER_CONTROL_CODE_MODE_CELL",
                    "USER_CONTROL_BACKGROUND_PROCESS",
                },
            )
            request.expected_control.CopyFrom(
                wire.ExpectedUserControl(
                    admission_deadline_ms=_uint(expected.get("admission_deadline_ms", 0), "admission_deadline_ms"),
                    operation=operation,
                    session_id=_required_string(expected, "session_id"),
                    host_session_id=_required_string(expected, "host_session_id"),
                    target=wire.UserControlTarget(
                        kind=kind,
                        target_id=_required_string(expected, "target_id"),
                    ),
                )
            )
        return protobuf_json(
            await connection.controller.request("query_command", request)
        )

    async def code_mode_cells(self, connection_id: str, body: dict[str, object]) -> dict[str, object]:
        if body:
            raise ValueError("code mode cell inspection takes no arguments")
        connection = await self._connection(connection_id)
        return protobuf_json(await connection.observer.request("code_mode_cells", wire.CodeModeCellsRequest()))

    async def subagent_capacity(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        read_only = bool(body.get("read_only", False))
        target = 0 if read_only else _bounded_uint(
            body.get("target"), "target", minimum=1, maximum=2_147_483_647
        )
        request = wire.SubagentCapacityRequest(
            expected_session_id=_required_string(body, "expected_session_id"),
            expected_host_session_id=_required_string(body, "expected_host_session_id"),
            read_only=read_only,
            target=target,
        )
        return protobuf_json(
            await connection.controller.request("subagent_capacity", request)
        )

    async def read_content(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        targets = [key for key in ("entry_id", "queue_item_id", "image_ref") if key in body]
        if len(targets) != 1 or not isinstance(body[targets[0]], str) or not body[targets[0]]:
            raise ValueError("exactly one content target is required")
        if targets[0] == "image_ref" and any(key in body for key in ("block_id", "image_ref_ordinal", "visualization_ordinal", "reasoning_ordinal")):
            raise ValueError("image reference content target is invalid")
        request = wire.ReadContentRequest(
            block_id=str(body.get("block_id", "")),
            offset_bytes=_uint(body.get("offset_bytes", 0), "offset_bytes"),
            limit_bytes=_bounded_uint(
                body.get("limit_bytes", 256 << 10),
                "limit_bytes",
                minimum=1,
                maximum=1 << 20,
            ),
        )
        if "image_ref_ordinal" in body:
            request.image_ref_ordinal = _uint(
                body["image_ref_ordinal"], "image_ref_ordinal"
            )
        if "visualization_ordinal" in body:
            request.visualization_ordinal = _uint(
                body["visualization_ordinal"], "visualization_ordinal"
            )
        if "reasoning_ordinal" in body:
            request.reasoning_ordinal = _uint(body["reasoning_ordinal"], "reasoning_ordinal")
        setattr(request, targets[0], body[targets[0]])
        return await self._reader_reply(connection_id, connection,
            await connection.controller.request("read_content", request))

    async def read_tool_output(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = browser_tool_output_request(body)
        return await self._reader_reply(connection_id, connection,
            await connection.controller.request("read_tool_output", request))

    async def list_background_processes(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ListBackgroundProcessesRequest(
            expected_session_id=_required_string(body, "expected_session_id"),
            expected_host_session_id=_required_string(body, "expected_host_session_id"),
            cursor=str(body.get("cursor", "")),
            maximum_items=_bounded_uint(
                body.get("maximum_items", 50),
                "maximum_items",
                minimum=1,
                maximum=50,
            ),
        )
        return protobuf_json(
            await connection.controller.request("list_background_processes", request)
        )

    async def read_background_process_log(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ReadBackgroundProcessLogRequest(
            expected_session_id=_required_string(body, "expected_session_id"),
            expected_host_session_id=_required_string(body, "expected_host_session_id"),
            process_id=_required_string(body, "process_id"),
            output_cursor=str(body.get("output_cursor", "")),
            max_output_chars=_bounded_uint(
                body.get("max_output_chars", 32_000),
                "max_output_chars",
                minimum=512,
                maximum=32_000,
            ),
        )
        return protobuf_json(
            await connection.controller.request("read_background_process_log", request)
        )

    async def resolve_interaction(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        decision_name = _required_string(body, "decision")
        decision = _enum_value(
            decision_name, allowed={"INTERACTION_ALLOW", "INTERACTION_DENY"}
        )
        request = wire.ResolveInteractionRequest(
            command_id=_required_string(body, "command_id"),
            expected_writer_generation=_uint(
                body.get("expected_writer_generation"),
                "expected_writer_generation",
            ),
            expected_owner_epoch=_uint(
                body.get("expected_owner_epoch"), "expected_owner_epoch"
            ),
            expected_live_revision=_uint(
                body.get("expected_live_revision"), "expected_live_revision"
            ),
            interaction_id=_required_string(body, "interaction_id"),
            decision=decision,
        )
        return protobuf_json(
            await connection.controller.request("resolve_interaction", request)
        )

    async def mcp_prompts(self, connection_id: str, body: dict[str, object], *, preview: bool):
        connection = await self._connection(connection_id)
        await self.require_chat_controller(connection_id, connection.generation,
                                           session_id=_required_string(body, "session_id"))
        allowed = {"session_id", "target", "arguments"} if preview else {"session_id", "offset", "limit", "query"}
        if set(body) - allowed:
            raise ValueError("unsupported MCP prompt fields")
        session = self.sessions.session_by_host_id(connection.host_session_id)
        if preview:
            result = await session.preview_mcp_prompt(body.get("target"), body.get("arguments", {}))
        else:
            result = session.list_mcp_prompts(offset=body.get("offset", 0), limit=body.get("limit", 200), query=body.get("query", ""))
        # A window takeover during a remote read invalidates its delivery.
        await self.require_chat_controller(connection_id, connection.generation,
                                           session_id=connection.session_id)
        return result

    async def capability_form(
        self,
        connection_id: str,
        body: dict[str, object],
        *,
        submit: bool,
    ) -> dict[str, object]:
        # The private input stays on this narrow HTTP path; it is never sent to
        # Protocol-v3 command/interaction DTOs, broadcasts or command history.
        required = {"interaction_id", "expected_owner_epoch", "expected_live_revision"}
        allowed = required | ({"decision", "submission"} if submit else set())
        if set(body) - allowed or not required <= set(body):
            raise ProtocolBridgeError(
                "CAPABILITY_FORM_INVALID", "能力表单请求不完整，请重新打开。"
            )
        connection = await self._connection(connection_id)
        if connection.role != "controller":
            raise ProtocolBridgeError(
                "CONTROLLER_REQUIRED", "请在当前控制此会话的窗口操作。"
            )
        session = self.sessions.session_by_host_id(connection.host_session_id)
        kwargs = dict(
            attachment_id=connection.controller.attachment_id,
            interaction_id=_required_string(body, "interaction_id"),
            expected_owner_epoch=_uint(
                body.get("expected_owner_epoch"), "expected_owner_epoch"
            ),
            expected_live_revision=_uint(
                body.get("expected_live_revision"), "expected_live_revision"
            ),
        )
        try:
            if not submit:
                return {"form": thaw_json(session.read_capability_form(**kwargs))}
            await session.resolve_capability_form(
                **kwargs,
                decision=body.get("decision"),
                submission=body.get("submission"),
            )
        except ConversationKernelConflict:
            raise ProtocolBridgeError(
                "CAPABILITY_FORM_STALE", "能力表单已变化或已关闭，请等待当前会话更新。"
            ) from None
        except Exception:
            # A validator may include the submitted secret in its exception.
            # Do not serialize it or attach it to a public/protocol error.
            raise ProtocolBridgeError(
                "CAPABILITY_FORM_INVALID",
                "配置尚未提交，请检查填写内容与当前连接后重试。",
            ) from None
        return {"submitted": body.get("decision") == "SUBMIT"}

    async def resolve_plan_interaction(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ResolvePlanInteractionRequest(
            command_id=_required_string(body, "command_id"),
            attempt_expected_writer_generation=_uint(
                body.get("attempt_expected_writer_generation"),
                "attempt_expected_writer_generation",
            ),
            interaction_id=_required_string(body, "interaction_id"),
            workflow_id=_required_string(body, "workflow_id"),
            expected_workflow_revision=_uint(
                body.get("expected_workflow_revision"),
                "expected_workflow_revision",
            ),
        )
        resolution_kind = _required_string(body, "resolution_kind")
        if resolution_kind == "question_option":
            request.question_answer.option_ordinal = _uint(
                body.get("option_ordinal"), "option_ordinal"
            )
        elif resolution_kind == "question_text":
            request.question_answer.free_text = _required_string(body, "free_text")
        elif resolution_kind == "draft":
            request.draft.decision = _enum_value(
                _required_string(body, "draft_decision"),
                allowed={
                    "PLAN_DRAFT_APPROVE",
                    "PLAN_DRAFT_REVISE",
                    "PLAN_DRAFT_CANCEL",
                },
            )
            if "feedback" in body:
                raise ValueError("Plan revision requires revision_prompt, not feedback")
            if "revision_prompt" in body:
                request.draft.revision_prompt.CopyFrom(_prompt_content_from_json(body["revision_prompt"]))
            if "source_queue_item_id" in body:
                request.draft.source_queue_item_id = _required_string(body, "source_queue_item_id")
        else:
            raise ValueError("unsupported Plan interaction resolution")
        return protobuf_json(
            await connection.controller.request("resolve_plan_interaction", request)
        )

    async def read_plan_question(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ReadPlanQuestionContentRequest(
            interaction_id=_required_string(body, "interaction_id")
        )
        return protobuf_json(
            await connection.controller.request("read_plan_question", request)
        )

    async def read_plan_draft(
        self, connection_id: str, body: dict[str, object]
    ) -> dict[str, object]:
        connection = await self._connection(connection_id)
        request = wire.ReadPlanDraftTextChunkRequest(
            interaction_id=_required_string(body, "interaction_id"),
            offset_utf8_bytes=_uint(
                body.get("offset_utf8_bytes", 0), "offset_utf8_bytes"
            ),
            limit_bytes=_bounded_uint(
                body.get("limit_bytes", MAXIMUM_PLAN_CHUNK_BYTES),
                "limit_bytes",
                minimum=MINIMUM_PLAN_CHUNK_BYTES,
                maximum=MAXIMUM_PLAN_CHUNK_BYTES,
            ),
        )
        expected_digest = body.get("expected_plan_utf8_digest")
        if expected_digest is not None:
            if not isinstance(expected_digest, str):
                raise ValueError("expected_plan_utf8_digest must be a string")
            request.expected_plan_utf8_digest = expected_digest
        return protobuf_json(
            await connection.controller.request("read_plan_draft", request)
        )

    async def aclose(self) -> None:
        task = self._close_task
        if task is None:
            task = asyncio.create_task(
                self._close_owner(), name="local-browser-bridge-close"
            )
            self._close_task = task
        await asyncio.shield(task)

    async def _close_owner(self) -> None:
        async with self._lock:
            self._closing = True
            connections = tuple(self._connections.values())
            for connection_id in tuple(self.file_previews.slots):
                self.file_previews.revoke(connection_id)
            self.file_previews.pending.clear()
            self._connections.clear()
            self._controller_by_session.clear()
            self._browser_instance_by_connection.clear()
            self._agent_reader_targets.clear()
        await asyncio.gather(
            *(connection.aclose() for connection in connections),
            return_exceptions=True,
        )

    async def _reader_reply(self, connection_id, connection, frame):
        if hasattr(connection, "_agent_reader_target"):
            if await self._connection(connection_id) is not connection:
                raise ProtocolTransportClosed()
        return protobuf_json(frame)

    async def _connection(self, connection_id: str) -> BrowserRuntimeConnection:
        stale: BrowserRuntimeConnection | None = None
        async with self._lock:
            if self._closing:
                raise RuntimeError("Desktop application is draining")
            connection = self._connections.get(connection_id)
            if connection is not None and not connection.is_open:
                self.file_previews.revoke(connection_id)
                stale = self._connections.pop(connection_id)
                self._agent_reader_targets.pop(connection_id, None)
                self._browser_instance_by_connection.pop(connection_id, None)
                if (
                    self._controller_by_session.get(connection.session_id)
                    == connection_id
                ):
                    self._controller_by_session.pop(connection.session_id, None)
                connection = None
        if stale is not None:
            await stale.aclose()
            raise ProtocolTransportClosed()
        if connection is None:
            raise KeyError(connection_id)
        target = self._agent_reader_targets.get(connection_id)
        if target is not None:
            _, root_id, agent_id = target
            try:
                await self.sessions.authorize_agent_reader(root_id, agent_id)
            except KeyError:
                await self.disconnect(connection_id)
                raise
            live = self.sessions.core._live_agent_session(agent_id)
            if live is None or live.host_session_id != connection.host_session_id or live.root_session_id != root_id:
                await self.disconnect(connection_id)
                raise ProtocolTransportClosed()
        if self.sessions.host_writer_unavailable(connection.host_session_id):
            raise ProtocolBridgeError("SESSION_WRITER_UNAVAILABLE", "连接已中断，正在恢复会话。")
        return connection

    @staticmethod
    def _connection_payload(
        connection: BrowserRuntimeConnection,
    ) -> dict[str, object]:
        return {
            "connection_id": connection.connection_id,
            "connection_generation": connection.generation,
            "session_id": connection.session_id,
            "role": connection.role,
            "live_hello": protobuf_json(connection.live_hello),
            "snapshot": protobuf_json(connection.initial_snapshot)["snapshot"],
            "live_control_snapshot": protobuf_json(connection.initial_live_control)[
                "live_control_snapshot"
            ],
        }


def _prompt_content_from_json(value: object) -> wire.PromptContent:
    if not isinstance(value, dict) or set(value) != {"parts"}:
        raise ValueError("prompt_content must contain only ordered parts")
    raw_parts = value["parts"]
    if not isinstance(raw_parts, list):
        raise ValueError("prompt_content.parts must be an array")
    result = wire.PromptContent()
    for raw_part in raw_parts:
        if not isinstance(raw_part, dict):
            raise ValueError("prompt content part must be an object")
        kind = raw_part.get("type")
        item = result.parts.add()
        if kind == "text" and set(raw_part) == {"type", "text"}:
            text = raw_part["text"]
            if not isinstance(text, str):
                raise ValueError("prompt text part must contain text")
            item.text = text
        elif kind == "annotation":
            annotation = annotation_from_value(raw_part)
            if annotation.source is None:
                raise ValueError("新建批注必须包含来源消息")
            item.annotation.quote = annotation.quote
            if annotation.comment is not None:
                item.annotation.comment = annotation.comment
            item.annotation.source.entry_id = annotation.source.entry_id
            item.annotation.source.start = annotation.source.start
            item.annotation.source.end = annotation.source.end
        elif kind == "image" and set(raw_part) == {
            "type",
            "content_base64",
            "declared_media_type",
        }:
            content = raw_part["content_base64"]
            media_type = raw_part["declared_media_type"]
            if not isinstance(content, str) or not isinstance(media_type, str):
                raise ValueError("prompt image part is invalid")
            try:
                decoded = base64.b64decode(content, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("prompt image content is not valid base64") from exc
            item.image.content = decoded
            item.image.declared_media_type = media_type
        else:
            raise ValueError("prompt content part has an invalid shape")
    return result


def _required_string(body: dict[str, object], field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} is required")
    return value


def _uint(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _bounded_uint(value: object, field: str, *, minimum: int, maximum: int) -> int:
    result = _uint(value, field)
    if not minimum <= result <= maximum:
        raise ValueError(f"{field} is out of bounds")
    return result


def _enum_value(name: str, *, allowed: Iterable[str]) -> int:
    if name not in allowed:
        raise ValueError(f"unsupported Protocol-v3 enum value: {name}")
    value = getattr(wire, name, None)
    if not isinstance(value, int):
        raise ValueError(f"unknown Protocol-v3 enum value: {name}")
    return value


__all__ = ["RendererBridge", "protobuf_json"]
