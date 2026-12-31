"""Internal HTTP/kernel lifecycle composed by the desktop host."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from enum import StrEnum
from importlib import import_module
import logging
import os
import random
import re
from pathlib import Path
import shutil
import tempfile
from typing import Awaitable, Callable
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies

from pulsara_agent.computer_use.backend import ComputerHost
from pulsara_agent.conversation_kernel.host import KernelHostCore, KernelHostCoreClosing
from pulsara_agent.llm.model_catalog import (
    ModelCatalogOwner,
    ModelsDevCatalogClient,
)
from pulsara_agent.llm.runtime import ModelRuntime
from pulsara_agent.settings import (
    LocalPostgresConfig,
    LocalSettingsStore,
    LocalSettingsUnavailable,
)
from pulsara_agent.storage.migrations.errors import (
    PostgresSchemaError,
    PostgresSchemaFailureCode,
)
from pulsara_agent.terminal_protocol.v3_gateway import TerminalKernelProtocolServer
from pulsara_agent.tool_permission import EffectivePermissionPolicy
from pulsara_agent.desktop_app.renderer_bridge import RendererBridge
from pulsara_agent.desktop_app.http_server import LocalHttpServer
from pulsara_agent.desktop_app.session_controller import LocalSessionController


class DesktopApplicationState(StrEnum):
    NEW = "NEW"
    STARTING = "STARTING"
    READY = "READY"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class DatabaseDataPlaneState(StrEnum):
    NOT_CONFIGURED = "database_not_configured"
    CONFIGURED_UNVERIFIED = "database_configured_unverified"
    UNAVAILABLE = "database_unavailable"
    SCHEMA_ACTION_REQUIRED = "database_schema_action_required"
    RESET_REQUIRED = "database_reset_required"
    RESETTING = "database_resetting"
    RESTART_REQUIRED = "database_restart_required"
    READY = "ready"


def packaged_static_root() -> Path:
    return Path(__file__).resolve().parent / "static"


class DesktopApplication:
    """Root owner for Kernel, Protocol-v3, renderer bridge, and HTTP."""

    def __init__(
        self,
        *,
        settings: LocalSettingsStore | None = None,
        memory_domain_id: str | None = None,
        trust_workspace_mcp_config: bool | None = None,
        permission_policy: EffectivePermissionPolicy | None = None,
        active_skill_names: frozenset[str] | None = None,
        port: int = 0,
        static_root: Path | None = None,
        catalog: ModelCatalogOwner | None = None,
        model_runtime: ModelRuntime | None = None,
        core: KernelHostCore | None = None,
        open_browser: Callable[[str], Awaitable[None]] | None = None,
        computer_host: ComputerHost | None = None,
        host: dict[str, str] | None = None,
        tls_identity=None,
    ) -> None:
        if not 0 <= port <= 65535:
            raise ValueError("desktop HTTP port is out of bounds")
        # A supplied execution owner determines its dependencies. Identity is
        # intentional: equal configuration documents are not the same owner.
        if core is not None:
            if computer_host is not None and computer_host is not core.computer_host:
                raise ValueError("Core and desktop must use the same computer host")
            if model_runtime is not None and model_runtime is not core.model_runtime:
                raise ValueError("Core and model_runtime must use the same owner")
            model_runtime = core.model_runtime
            if memory_domain_id is not None and memory_domain_id != core.memory_domain_id:
                raise ValueError("Core and desktop must use the same memory domain")
            memory_domain_id = core.memory_domain_id
            if permission_policy is not None and permission_policy != core.root_permission_policy:
                raise ValueError("Core and desktop must use the same permission policy")
            if active_skill_names is not None and active_skill_names != core.root_active_skill_names:
                raise ValueError("Core and desktop must use the same active skills")
            if trust_workspace_mcp_config is not None and trust_workspace_mcp_config != core.trust_workspace_mcp_config:
                raise ValueError("Core and desktop must use the same workspace MCP trust")
        if memory_domain_id is None:
            memory_domain_id = "u_local"
        if model_runtime is not None:
            if settings is not None and settings is not model_runtime.settings:
                raise ValueError("Model runtime and settings must use the same owner")
            if catalog is not None and catalog is not model_runtime.catalog:
                raise ValueError("Model runtime and catalog must use the same owner")
            settings = model_runtime.settings
            catalog = model_runtime.catalog
        self.settings = settings if settings is not None else LocalSettingsStore()
        self.catalog = catalog if catalog is not None else ModelCatalogOwner(ModelsDevCatalogClient())
        self.catalog.diagnostic_scrubber = self._catalog_diagnostic_scrubber
        self.model_runtime = model_runtime if model_runtime is not None else ModelRuntime.production(
            settings=self.settings,
            catalog=self.catalog,
        )
        self.requested_port = port
        self.static_root = (static_root or packaged_static_root()).resolve()
        self.host = host
        self.tls_identity = tls_identity
        self.workspace_directories = None
        if host is not None:
            from pulsara_agent.desktop_app.workspace_directories import WorkspaceDirectories
            self.workspace_directories = WorkspaceDirectories()
        self.core = core if core is not None else KernelHostCore.production(
            model_runtime=self.model_runtime, open_browser=open_browser, computer_host=computer_host,
            memory_domain_id=memory_domain_id,
            permission_policy=permission_policy,
            active_skill_names=active_skill_names if active_skill_names is not None else frozenset(),
            trust_workspace_mcp_config=bool(trust_workspace_mcp_config),
            workspace_validator=(lambda path: self.workspace_directories.select(str(path))) if self.workspace_directories is not None else None,
        )
        self.permission_policy = self.core.root_permission_policy
        self.active_skill_names = self.core.root_active_skill_names
        self.sessions = LocalSessionController(
            core=self.core,
            memory_domain_id=memory_domain_id,
            trust_workspace_mcp_config=self.core.trust_workspace_mcp_config,
            permission_policy=self.permission_policy,
            active_skill_names=self.active_skill_names,
        )
        self.scheduled_tasks = self.core.scheduled_tasks
        self.protocol_server: TerminalKernelProtocolServer | None = None
        self.bridge: RendererBridge | None = None
        self.http: LocalHttpServer | None = None
        self.state = DesktopApplicationState.NEW
        self.database_state = DatabaseDataPlaneState.NOT_CONFIGURED
        self._runtime_directory: Path | None = None
        self._start_lock = asyncio.Lock()
        self._database_lock = asyncio.Lock()
        self._close_task: asyncio.Task[None] | None = None
        self._initial_catalog_task: asyncio.Task[None] | None = None
        self._initial_catalog_settled = False
        self._catalog_retry_task: asyncio.Task[None] | None = None
        self._catalog_retry_wake = asyncio.Event()
        self._sdk_warmup_task: asyncio.Task[None] | None = None

    @property
    def ready(self) -> bool:
        return self.state is DesktopApplicationState.READY

    @property
    def model_catalog_loading(self) -> bool:
        return not self._initial_catalog_settled

    @property
    def draining(self) -> bool:
        return self.state in {
            DesktopApplicationState.DRAINING,
            DesktopApplicationState.STOPPED,
            DesktopApplicationState.FAILED,
        }

    @property
    def origin(self) -> str:
        if self.http is None:
            raise RuntimeError("Pulsara local HTTP listener is unavailable")
        return self.http.origin

    @property
    def workbench_exit_ready(self) -> bool:
        return self.core.workbench_exit_ready and (
            self.http is None or self.http.local_children_stopped
        )

    async def start(self) -> None:
        async with self._start_lock:
            if self.state is not DesktopApplicationState.NEW:
                raise RuntimeError("Pulsara desktop application already started")
            self.state = DesktopApplicationState.STARTING
            try:
                if not (self.static_root / "index.html").is_file():
                    raise FileNotFoundError(
                        "Pulsara local frontend assets are missing; run "
                        "`cd frontend && npm run build:desktop`."
                    )
                runtime_directory = Path(tempfile.mkdtemp(prefix="pulsara-desktop-"))
                os.chmod(runtime_directory, 0o700)
                self._runtime_directory = runtime_directory
                protocol_server = TerminalKernelProtocolServer(
                    socket_path=runtime_directory / "terminal-v3.sock",
                    session_provider=self.sessions.session_by_host_id,
                    on_attachment_closed=self.sessions.attachment_closed,
                    wait_for_idle_unload=self.sessions.core.wait_for_idle_unload,
                )
                await protocol_server.start()
                if self.state is not DesktopApplicationState.STARTING or self._close_task is not None:
                    await protocol_server.close()
                    raise KernelHostCoreClosing("Desktop application is draining")
                self.protocol_server = protocol_server
                bridge = RendererBridge(
                    sessions=self.sessions, protocol_server=protocol_server
                )
                self.bridge = bridge
                http = LocalHttpServer(
                    sessions=self.sessions,
                    scheduled_tasks=self.scheduled_tasks,
                    bridge=bridge,
                    static_root=self.static_root,
                    requested_port=self.requested_port,
                    is_ready=lambda: self.ready,
                    is_draining=lambda: self.draining,
                    settings=self.settings,
                    catalog=self.catalog,
                    model_runtime=self.model_runtime,
                    database_state=lambda: self.database_state.value,
                    refresh_database_state=self.refresh_database_state,
                    reset_postgres=self.reset_postgres,
                    model_catalog_loading=lambda: self.model_catalog_loading,
                    model_catalog_recovering=lambda: self.catalog.snapshot is None and self._initial_catalog_settled and not self.draining,
                    refresh_model_catalog=self.refresh_model_catalog,
                    host=self.host,
                    ssl_context=self.tls_identity.context if self.tls_identity is not None else None,
                    workspace_directories=self.workspace_directories,
                )
                await http.start()
                if self.state is not DesktopApplicationState.STARTING or self._close_task is not None:
                    await http.aclose()
                    raise KernelHostCoreClosing("Desktop application is draining")
                self.http = http
                self._initial_catalog_task = asyncio.create_task(
                    self._refresh_initial_catalog(), name="desktop-initial-model-catalog",
                )
                self._initial_catalog_task.add_done_callback(self._observe_initial_catalog_completion)
                await self.refresh_database_state()
                if self.state is not DesktopApplicationState.STARTING or self._close_task is not None:
                    raise KernelHostCoreClosing("Desktop application is draining")
                self.state = DesktopApplicationState.READY
                self._sdk_warmup_task = asyncio.create_task(
                    self._warm_sdk_imports(), name="desktop-sdk-warmup",
                )
            except BaseException:
                self.state = DesktopApplicationState.FAILED
                await self.aclose()
                raise

    @staticmethod
    def _import_mcp_sdk() -> None:
        import_module("pulsara_agent.conversation_kernel.mcp.sdk_facade")
        import_module("pulsara_agent.conversation_kernel.mcp.oauth")
        import_module("pulsara_agent.conversation_kernel.mcp.supervisor")

    async def _warm_sdk_imports(self) -> None:
        # Only normal dependency imports: no clients, connections or model
        # calls. Real operations retain their ordinary imports and errors.
        def warm() -> None:
            for label, load in (("OpenAI", lambda: import_module("openai")), ("MCP", self._import_mcp_sdk)):
                try:
                    load()
                except BaseException as error:
                    logging.getLogger(__name__).warning(
                        "%s SDK background import failed", label, exc_info=error,
                    )

        await asyncio.to_thread(warm)

    async def _close_sdk_warmup(self) -> None:
        # Cancelling a to_thread wrapper would leave its physical import
        # running. The existing shielded application-close owner joins the
        # worker without cancellation before releasing application resources.
        if self._sdk_warmup_task is not None:
            await self._sdk_warmup_task

    async def _refresh_initial_catalog(self) -> None:
        # ModelCatalogOwner and its client retain parsing, network and snapshot
        # ownership. Opening the local shell only observes this initial attempt.
        try:
            await self.catalog.refresh()
        except Exception:
            if not self.draining:
                self._catalog_retry_task = asyncio.create_task(
                    self._retry_catalog(), name="desktop-model-catalog-recovery",
                )
        finally:
            self._initial_catalog_settled = True
        async with self._database_lock:
            await self._start_scheduler_if_prepared()

    def _catalog_diagnostic_scrubber(self) -> Callable[[str], str]:
        scrub = self.settings.read().credential_scrub_set()
        for proxy in getproxies().values():
            if not isinstance(proxy, str) or "://" not in proxy:
                continue
            parsed = urlsplit(proxy)
            for value in (parsed.username, parsed.password):
                if value:
                    scrub.observe(value)
                    scrub.observe(unquote(value))

        def clean(text: str) -> str:
            # Unknown URL credentials are removed even if proxy settings changed
            # while a request was in flight.
            text = re.sub(r"(https?://)[^\s/@]+@", r"\1[REDACTED]@", text)
            return scrub.scrub_text(text)

        return clean

    async def refresh_model_catalog(self):
        try:
            result = await self.catalog.refresh()
            async with self._database_lock:
                await self._start_scheduler_if_prepared()
            return result
        finally:
            # A manual attempt has already run; wake the retry owner to observe
            # its result and start a fresh delay, without issuing a second fetch.
            self._catalog_retry_wake.set()

    async def _retry_catalog(self) -> None:
        delay = 2.0
        while not self.draining and self.catalog.snapshot is None:
            self._catalog_retry_wake.clear()
            if await self._wait_catalog_retry(delay * random.uniform(0.8, 1.0)):
                continue
            if self.draining or self.catalog.snapshot is not None:
                return
            try:
                await self.catalog.refresh()
                async with self._database_lock:
                    await self._start_scheduler_if_prepared()
            except Exception:
                delay = min(delay * 2, 60.0)

    async def _wait_catalog_retry(self, delay: float) -> bool:
        try:
            await asyncio.wait_for(self._catalog_retry_wake.wait(), delay)
        except TimeoutError:
            return False
        return True

    @staticmethod
    def _observe_initial_catalog_completion(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logging.getLogger(__name__).error(
                "Initial model catalog startup continuation failed", exc_info=error,
            )

    async def _start_scheduler_if_prepared(self) -> None:
        # Initial models.dev resolution must settle before due tasks can be
        # prepared. Failure still starts scheduling, as the previous path did.
        if (
            self._initial_catalog_settled
            and self.database_state is DatabaseDataPlaneState.READY
            and not self.draining
        ):
            await self.core.notify_scheduled_tasks_changed()

    async def _close_initial_catalog(self) -> None:
        tasks = (self._initial_catalog_task, self._catalog_retry_task)
        if self._catalog_retry_task is not None and not self._catalog_retry_task.done():
            self._catalog_retry_task.cancel()
        await self.catalog.aclose()
        if self._initial_catalog_task is not None and not self._initial_catalog_task.done():
            self._initial_catalog_task.cancel()
        for task in tasks:
            if task is not None:
                with suppress(asyncio.CancelledError):
                    await task

    async def refresh_database_state(self) -> DatabaseDataPlaneState:
        async with self._database_lock:
            return await self._refresh_database_state()

    async def _refresh_database_state(self) -> DatabaseDataPlaneState:
        if self.database_state is DatabaseDataPlaneState.RESTART_REQUIRED:
            return self.database_state
        try:
            configured = self.settings.read().postgres
        except LocalSettingsUnavailable:
            self.database_state = DatabaseDataPlaneState.NOT_CONFIGURED
            return self.database_state
        if configured is None:
            self.database_state = DatabaseDataPlaneState.NOT_CONFIGURED
            return self.database_state
        try:
            await self.sessions.prepare()
        except PostgresSchemaError as exc:
            if exc.code is PostgresSchemaFailureCode.MIGRATION_UNIVERSE_RESET_REQUIRED:
                self.database_state = DatabaseDataPlaneState.RESET_REQUIRED
                return self.database_state
            action_codes = {
                PostgresSchemaFailureCode.UNMANAGED_DATABASE,
                PostgresSchemaFailureCode.CATALOG_DRIFT,
                PostgresSchemaFailureCode.EXTENSION_MISSING,
                PostgresSchemaFailureCode.EXTENSION_TOO_OLD,
                PostgresSchemaFailureCode.PRIVILEGE_MISSING,
            }
            self.database_state = (
                DatabaseDataPlaneState.SCHEMA_ACTION_REQUIRED
                if exc.code in action_codes
                else DatabaseDataPlaneState.UNAVAILABLE
            )
        except Exception:
            self.database_state = DatabaseDataPlaneState.UNAVAILABLE
        else:
            self.database_state = DatabaseDataPlaneState.READY
            await self._start_scheduler_if_prepared()
        return self.database_state

    async def reset_postgres(self, postgres: LocalPostgresConfig) -> dict[str, object]:
        """Keep the settings shell alive while resetting the confirmed database."""
        from time import monotonic
        from pulsara_agent.storage.migrations.runner import PostgresMigrationRunner

        runner = PostgresMigrationRunner(
            admin_dsn=postgres.admin_dsn or "", runtime_dsn=postgres.runtime_dsn
        )
        async with self._database_lock:
            restart_required = (
                self.core.has_database_resources
                or self.database_state is DatabaseDataPlaneState.RESTART_REQUIRED
            )
            self.database_state = DatabaseDataPlaneState.RESETTING
            try:
                if restart_required:
                    # Existing close owners settle live effects before any SQL
                    # deletion. A failure leaves the database untouched.
                    if self.bridge is not None:
                        await self.bridge.aclose()
                    if self.protocol_server is not None:
                        await self.protocol_server.close()
                    await self._close_kernel()
                work = asyncio.create_task(
                    asyncio.to_thread(
                        runner.reset, deadline_monotonic=monotonic() + 300.0
                    )
                )
                # A disconnected HTTP waiter cannot release the maintenance
                # lock while its physical deletion/installation is still running.
                cancelled: asyncio.CancelledError | None = None
                while not work.done():
                    try:
                        await asyncio.shield(work)
                    except asyncio.CancelledError as exc:
                        cancelled = cancelled or exc
                    except BaseException:
                        break
                report = work.result()
                if cancelled is not None:
                    raise cancelled
                return {**report.to_dict(), "restart_required": restart_required}
            finally:
                self.database_state = (
                    DatabaseDataPlaneState.RESTART_REQUIRED
                    if restart_required
                    else DatabaseDataPlaneState.CONFIGURED_UNVERIFIED
                )
                if not restart_required:
                    await self._refresh_database_state()

    async def aclose(self) -> None:
        task = self._close_task
        if task is None:
            task = asyncio.create_task(
                self._close_owner(), name="pulsara-desktop-close"
            )
            self._close_task = task
        waiter_cancelled: asyncio.CancelledError | None = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                waiter_cancelled = waiter_cancelled or exc
                continue
            except BaseException:
                break
        if task.cancelled():
            raise asyncio.CancelledError
        task.result()
        if waiter_cancelled is not None:
            raise waiter_cancelled

    async def _close_kernel(self, shutdown_task: asyncio.Task[None] | None = None) -> None:
        # Core stops scheduling and execution admission immediately. Desktop's
        # existing operation owners finish their bridge work and release the
        # Core reservations that the same shutdown owner must join.
        outcomes = await asyncio.gather(
            asyncio.shield(shutdown_task) if shutdown_task is not None else self.core.shutdown(),
            self.sessions.aclose(), return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome

    async def _close_owner(self) -> None:
        failed = self.state is DesktopApplicationState.FAILED
        if self.state is DesktopApplicationState.STOPPED:
            return
        if not failed:
            self.state = DesktopApplicationState.DRAINING
        # Stop execution and owned child admission before joining catalog I/O,
        # imports or the database maintenance lock. Each task still joins its
        # original owner; the host observes their actual completion facts.
        kernel_shutdown = asyncio.create_task(self.core.shutdown(), name="desktop-kernel-shutdown")
        preview_close: asyncio.Task[None] | None = None
        if self.http is not None:
            self.http.stop_admission()
            preview_close = asyncio.create_task(self.http.close_local_children(), name="desktop-preview-close")
        close_error: BaseException | None = None

        async def close(operation) -> None:
            nonlocal close_error
            try:
                await operation()
            except BaseException as exc:
                close_error = close_error or exc

        # Join the remote attempt before closing owners it may wake. Cancel
        # outside the database lock: its completion also uses that lock.
        await close(self._close_initial_catalog)
        await close(self._close_sdk_warmup)
        # HTTP stays bound but its admission middleware now sees DRAINING.
        async with self._database_lock:
            if self.bridge is not None:
                await close(self.bridge.aclose)
                self.bridge = None
            if self.protocol_server is not None:
                await close(self.protocol_server.close)
                self.protocol_server = None
            await close(lambda: self._close_kernel(kernel_shutdown))
        if preview_close is not None:
            await close(lambda: asyncio.shield(preview_close))
        if self.http is not None:
            await close(self.http.aclose)
            if self.http.local_children_stopped:
                self.http = None
        runtime_directory = self._runtime_directory
        self._runtime_directory = None
        if runtime_directory is not None:
            with suppress(FileNotFoundError):
                shutil.rmtree(runtime_directory)
        self.state = (
            DesktopApplicationState.FAILED
            if failed
            else DesktopApplicationState.STOPPED
        )
        if close_error is not None:
            raise close_error


__all__ = [
    "DesktopApplication",
    "DesktopApplicationState",
    "packaged_static_root",
]
