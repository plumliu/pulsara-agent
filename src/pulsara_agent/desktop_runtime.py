"""Private Electron child entry point; existing owners retain all execution semantics.

The parent owns PostgreSQL processes. This module composes its private Unix-socket
endpoint with ordinary local settings and calls the existing baseline/app owners.
stdin/stdout are a dedicated JSON-lines channel; all ordinary output is stderr.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import socket
import stat
import sys
from time import monotonic
from typing import TYPE_CHECKING

from pulsara_agent.capability.pulsara_home import require_pulsara_home
from pulsara_agent.identity import is_valid_id, random_id

if TYPE_CHECKING:
    from pulsara_agent.settings import LocalPostgresConfig


def diagnostics_path() -> Path:
    return require_pulsara_home() / "desktop" / "diagnostics.sock"


def acquire_kernel_lock(*, wait: bool = False) -> int:
    """OS lifetime lock; a prior child keeps ownership through its close path."""
    import fcntl

    directory = require_pulsara_home() / "desktop"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = directory.stat()
    if directory.resolve() != directory or metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) & 0o077:
        raise RuntimeError("desktop directory must be private to this user")
    descriptor = os.open(directory / "kernel.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def validate_managed_postgres(postgres: LocalPostgresConfig) -> None:
    """Reject any endpoint except the host's dedicated private socket directory."""
    from psycopg.conninfo import conninfo_to_dict

    endpoint = None
    for dsn, role in ((postgres.admin_dsn, "pulsara_admin"),
                      (postgres.runtime_dsn, "pulsara_runtime")):
        fields = conninfo_to_dict(dsn or "")
        if set(fields) - {"host", "port", "dbname", "user"}:
            raise ValueError("desktop PostgreSQL connection contains unsupported options")
        host = Path(fields.get("host", ""))
        private_root = require_pulsara_home() / "desktop"
        if (not host.is_absolute() or not host.is_relative_to(private_root)
                or host.resolve() != host or fields.get("dbname") != "pulsara"
                or fields.get("user") != role):
            raise ValueError("desktop PostgreSQL must use its dedicated private Unix socket")
        for directory in (private_root, host):
            info = directory.stat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("desktop PostgreSQL socket directory must be private to this user")
        target = (host, fields.get("port", "5432"))
        if endpoint is not None and endpoint != target:
            raise ValueError("desktop PostgreSQL role endpoints differ")
        endpoint = target


def prepare_database(postgres: LocalPostgresConfig, *, initialize: bool) -> None:
    """Create roles/database only on first initialization; never reset on failure."""
    from psycopg.conninfo import make_conninfo
    from pulsara_agent.storage.postgres_endpoint import ResolvedPostgresConnectionFactory
    from pulsara_agent.storage.migrations.runner import PostgresMigrationRunner

    validate_managed_postgres(postgres)
    # The 300s deadline is the existing schema-management operation boundary.
    deadline = monotonic() + 300.0
    bootstrap = ResolvedPostgresConnectionFactory(
        make_conninfo(postgres.admin_dsn, dbname="postgres"),
        application_name="pulsara-desktop-bootstrap",
    )
    with bootstrap.connect(deadline_monotonic=deadline, autocommit=True) as connection:
        role = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin "
            "FROM pg_catalog.pg_roles WHERE rolname = 'pulsara_runtime'"
        ).fetchone()
        if role is None:
            if not initialize:
                raise RuntimeError("managed PostgreSQL runtime role is missing")
            connection.execute("CREATE ROLE pulsara_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
        elif tuple(role) != (False, False, False, False, False, True):
            raise RuntimeError("managed PostgreSQL runtime role has unexpected privileges")
        database = connection.execute(
            "SELECT pg_catalog.pg_get_userbyid(datdba) FROM pg_catalog.pg_database WHERE datname = 'pulsara'"
        ).fetchone()
        if database is None:
            if not initialize:
                raise RuntimeError("managed Pulsara database is missing")
            connection.execute("CREATE DATABASE pulsara OWNER pulsara_admin")
        elif database[0] != "pulsara_admin":
            raise RuntimeError("managed Pulsara database has an unexpected owner")
    PostgresMigrationRunner(admin_dsn=postgres.admin_dsn or "", runtime_dsn=postgres.runtime_dsn).migrate(
        deadline_monotonic=deadline
    )


def database_diagnostic(postgres: LocalPostgresConfig, *, command: str,
                        deadline_seconds: float, deep: bool = False) -> dict:
    from pulsara_agent.storage.migrations.runner import _read_identity_from_connection, read_migration_ledger
    from pulsara_agent.storage.migrations.verifier import classify_migration_history
    from pulsara_agent.storage.postgres_connection_provider import PostgresRuntimeConnectionFactory

    if command not in {"status", "verify"} or not 1 <= deadline_seconds <= 3600:
        raise ValueError("invalid database diagnostic")
    deadline = monotonic() + deadline_seconds
    factory = PostgresRuntimeConnectionFactory(postgres.runtime_dsn)
    if command == "status":
        with factory.connect(deadline_monotonic=deadline, autocommit=False) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                identity = _read_identity_from_connection(connection)
                rows = read_migration_ledger(connection)
        return {
            "status": classify_migration_history(rows).value,
            "database_name": identity.database_name,
            "runtime_role": identity.runtime_role,
        }
    if deep:
        return factory.verify_deep(deadline_monotonic=deadline).result.to_dict()
    bundle = factory.verify(deadline_monotonic=deadline)
    return {
        "status": "verified",
        "database_name": bundle.binding.database_name,
        "runtime_role": bundle.binding.runtime_role,
    }


def request_database_diagnostic(*, command: str, deadline_seconds: float, deep: bool = False) -> dict:
    """CLI reads the running managed instance; it never starts or connects to PG."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(deadline_seconds + 1)
            client.connect(str(diagnostics_path()))
            client.sendall((json.dumps({"command": command, "deadline_seconds": deadline_seconds, "deep": deep}) + "\n").encode())
            with client.makefile("rb") as stream:
                result = json.loads(stream.readline())
    except (OSError, ValueError) as exc:
        raise RuntimeError("Pulsara desktop database is unavailable; open the desktop application first") from exc
    if result.get("status") == "error":
        raise RuntimeError(result.get("detail", "managed database diagnostic failed"))
    return result


async def inspect_quit(application) -> dict:
    # Read existing owners at request time; no host-side task cache or new authority.
    sessions = await application.sessions.list_sessions()
    scheduled_count = 0
    cursor = None
    while True:
        page = await application.scheduled_tasks.list(cursor=cursor, status="ACTIVE")
        scheduled_count += len(page["tasks"])
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    return {"activeTasks": sum(not item.get("can_archive", False) for item in sessions),
            "scheduledTasks": scheduled_count}


async def run_desktop_child(reader: asyncio.StreamReader, emit, *, application_factory=None,
                            database_preparer=prepare_database, writer: asyncio.StreamWriter | None = None) -> int:
    """Serve the finite host control surface and close through the original owner."""
    from pulsara_agent.primitives.permission import DEFAULT_PERMISSION_MODE
    from pulsara_agent.tool_permission import preset_to_policy
    from pulsara_agent.desktop_app.application import DesktopApplication, DatabaseDataPlaneState
    from pulsara_agent.settings import LocalPostgresConfig, LocalSettingsStore
    from pulsara_agent.computer_use.transport import CONTROL_LINE_BYTES, DesktopComputerHost

    application = None
    server = None
    commands_task = None
    application_start_task = None
    stop = asyncio.Event()
    host_emit = emit
    channel_closed = False

    def emit(value):
        nonlocal channel_closed
        if channel_closed:
            return
        try:
            host_emit(value)
        except ConnectionError:
            # A dead Electron parent closes both pipes. Losing the status pipe
            # must never bypass the original application close/settlement owner.
            channel_closed = True
            request_stop()
    computer_host = DesktopComputerHost(emit, drain=writer.drain if writer is not None else None)
    settings = None
    failed = False
    ready_announced = False
    shutdown_clean = True
    workbench_exit_requested = False
    kernel_lock = None
    socket_path = diagnostics_path()
    loop = asyncio.get_running_loop()
    installed = []
    oauth_pending: dict[str, asyncio.Future] = {}
    inspections: set[asyncio.Task] = set()

    def close_oauth_requests():
        for future in tuple(oauth_pending.values()):
            if not future.done():
                future.set_exception(ConnectionError("desktop host control channel closed"))

    async def open_oauth_browser(url: str) -> None:
        if stop.is_set() or channel_closed:
            raise ConnectionError("desktop host is closing")
        identifier = random_id("request")
        while identifier in oauth_pending:
            identifier = random_id("request")
        future = loop.create_future()
        oauth_pending[identifier] = future
        try:
            emit({"type": "open-oauth-browser", "requestId": identifier, "url": url})
            if stop.is_set() or channel_closed:
                raise ConnectionError("desktop host control channel closed")
            if not await future:
                raise RuntimeError("desktop host could not open the OAuth browser")
        finally:
            oauth_pending.pop(identifier, None)

    def request_stop():
        close_oauth_requests()
        stop.set()
        computer_host.close()

    output_closed = None
    if writer is not None:
        output_closed = asyncio.create_task(writer.wait_closed(), name="desktop-output-closed")
        output_closed.add_done_callback(lambda _task: request_stop())

    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, request_stop)
            installed.append(signum)
        except (NotImplementedError, RuntimeError):
            pass

    def error_text(exc):
        text = f"{type(exc).__name__}: {exc}"
        if settings is not None:
            with suppress(Exception):
                return settings.read().credential_scrub_set().scrub_text(text)
        return text

    async def inspect(request_id):
        try:
            reply = await inspect_quit(application)
        except Exception as exc:
            reply = {"error": error_text(exc)}
        if not stop.is_set():
            emit({"type": "quit-state", "requestId": request_id, **reply})

    async def commands():
        nonlocal workbench_exit_requested
        while not stop.is_set():
            line = await reader.readline()
            if not line:
                request_stop()
                return
            if not line.endswith(b"\n") or len(line) > CONTROL_LINE_BYTES:
                raise ValueError("incomplete desktop host command")
            request = json.loads(line.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("invalid desktop host command")
            if request == {"type": "shutdown"}:
                request_stop()
            elif request == {"type": "shutdown-workbench"}:
                # Only the trusted native Quit/Restart action grants permission
                # to discard this runtime; database reset uses full shutdown.
                workbench_exit_requested = True
                request_stop()
            elif request.get("type") in ("computer-result", "computer-stop", "computer-chunk"):
                await computer_host.accept(request)
            elif (set(request) == {"type", "requestId"}
                  and request["type"] == "inspect-quit" and is_valid_id(request["requestId"], "request")):
                # A database-backed UI query cannot block a desktop revocation,
                # cancellation settlement, OAuth response or EOF on the pipe.
                pending_inspection = asyncio.create_task(inspect(request["requestId"]), name="desktop-inspect-quit")
                inspections.add(pending_inspection)
                pending_inspection.add_done_callback(inspections.discard)
            elif (isinstance(request, dict) and set(request) == {"type", "requestId", "opened"}
                  and request["type"] == "open-oauth-browser-result"
                  and is_valid_id(request["requestId"], "request") and type(request["opened"]) is bool):
                pending = oauth_pending.get(request["requestId"])
                if pending is not None and not pending.done():
                    pending.set_result(request["opened"])
            else:
                raise ValueError("unsupported desktop host command")

    async def diagnostic(reader, writer):
        try:
            request = json.loads(await reader.readline())
            if not isinstance(request, dict) or set(request) != {"command", "deadline_seconds", "deep"}:
                raise ValueError("invalid diagnostic request")
            if type(request["deep"]) is not bool or type(request["deadline_seconds"]) not in {int, float}:
                raise ValueError("invalid diagnostic fields")
            result = await asyncio.to_thread(database_diagnostic, settings.read().postgres, **request)
        except Exception as exc:
            result = {"status": "error", "detail": error_text(exc)}
        try:
            writer.write((json.dumps(result) + "\n").encode())
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        line = await reader.readline()
        if not line:
            return 0
        if not line.endswith(b"\n"):
            raise ValueError("incomplete desktop startup frame")
        request = json.loads(line)
        if (not isinstance(request, dict) or set(request) not in ({"type", "postgres", "initialize"}, {"type", "postgres", "initialize", "host"})
                or request["type"] != "start" or type(request["initialize"]) is not bool
                or not isinstance(request["postgres"], dict)
                or set(request["postgres"]) != {"runtime_dsn", "admin_dsn"}):
            raise ValueError("invalid desktop startup frame")
        host = request.get("host")
        if host is not None:
            if (not isinstance(host, dict) or set(host) != {"platform", "executionDomain", "distribution", "user", "interopHelper"}
                    or host["platform"] != "win32" or host["executionDomain"] != "wsl"
                    or not all(isinstance(value, str) and value and not any(ord(character) < 32 or ord(character) == 127 for character in value) for value in host.values())
                    or not Path(host["interopHelper"]).is_absolute()):
                raise ValueError("invalid WSL desktop host profile")
            from pulsara_agent.windows_interop import configure_interop
            configure_interop(helper_path=host["interopHelper"], distribution=host["distribution"], user=host["user"])
        kernel_lock = acquire_kernel_lock()
        postgres = LocalPostgresConfig(**request["postgres"])
        settings = LocalSettingsStore(postgres=postgres)
        # Read now so a malformed user document cannot be replaced by initialization.
        settings.read()
        emit({"type": "starting"})
        if stop.is_set():
            return 0
        commands_task = asyncio.create_task(commands(), name="desktop-host-control")
        commands_task.add_done_callback(lambda _task: request_stop())
        await asyncio.to_thread(database_preparer, postgres, initialize=request["initialize"])
        if stop.is_set():
            if commands_task.done():
                commands_task.result()
            return 0
        factory = application_factory or DesktopApplication
        options = {}
        tls_identity = None
        if host is not None:
            from pulsara_agent.desktop_app.tls_identity import create_desktop_tls_identity
            tls_identity = create_desktop_tls_identity(require_pulsara_home() / "desktop")
            options = {"open_browser": open_oauth_browser, "host": host, "tls_identity": tls_identity}
        application = factory(settings=settings, permission_policy=preset_to_policy(DEFAULT_PERMISSION_MODE),
                              computer_host=computer_host, **options)
        application_start_task = asyncio.create_task(
            application.start(), name="desktop-application-start"
        )
        startup_stop = asyncio.create_task(stop.wait(), name="desktop-start-stop")
        try:
            await asyncio.wait(
                (application_start_task, startup_stop), return_when=asyncio.FIRST_COMPLETED
            )
            if stop.is_set():
                # Detach only the startup waiter. Core retains its admitted
                # initialization and data workers; the original application
                # close below owns their physical settlement.
                if not application_start_task.done():
                    application_start_task.cancel()
            else:
                await application_start_task
        finally:
            startup_stop.cancel()
            with suppress(asyncio.CancelledError):
                await startup_stop
        if not stop.is_set():
            if application.database_state != DatabaseDataPlaneState.READY:
                raise RuntimeError(f"managed database is not ready: {application.database_state}")
            socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Electron's single-instance lock owns this path; stale socket only.
            if socket_path.exists() or socket_path.is_symlink():
                if not stat.S_ISSOCK(socket_path.lstat().st_mode):
                    raise RuntimeError("desktop diagnostic path is not a socket")
                socket_path.unlink()
            server = await asyncio.start_unix_server(diagnostic, path=socket_path)
            os.chmod(socket_path, 0o600)
            if not stop.is_set():
                reply = {"type": "ready", "origin": application.origin, "database_state": application.database_state.value}
                if tls_identity is not None:
                    reply["certificatePem"] = tls_identity.certificate_pem
                ready_announced = True
                emit(reply)
        await stop.wait()
        if commands_task.done():
            commands_task.result()
    except Exception as exc:
        failed = True
        from pulsara_agent.settings import LocalSettingsInvalid
        from pulsara_agent.storage.migrations.errors import PostgresSchemaError, PostgresSchemaFailureCode
        reset_required = not ready_announced and (
            isinstance(exc, LocalSettingsInvalid) or
            isinstance(exc, PostgresSchemaError) and exc.code in {
                PostgresSchemaFailureCode.MIGRATION_UNIVERSE_RESET_REQUIRED,
                PostgresSchemaFailureCode.CATALOG_DRIFT,
            }
        )
        emit({"type": "failed", "error": error_text(exc),
              "phase": "runtime" if ready_announced else "startup",
              **({"resetRequired": reset_required} if not ready_announced else {})})
    finally:
        computer_host.close()
        emit({"type": "stopping"})
        if server is not None:
            server.close()
            await server.wait_closed()
            socket_path.unlink(missing_ok=True)
        if commands_task is not None:
            commands_task.cancel()
            try:
                await commands_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                shutdown_clean = False
                failed = True
                emit({"type": "failed", "error": error_text(exc), "phase": "shutdown"})
        close_oauth_requests()
        for inspection in inspections:
            inspection.cancel()
        await asyncio.gather(*inspections, return_exceptions=True)
        if application is not None:
            try:
                if workbench_exit_requested:
                    close_task = asyncio.create_task(
                        application.aclose(), name="desktop-workbench-close"
                    )
                    close_failure_reported = False
                    while True:
                        deadline = application.core.workbench_exit_deadline
                        if close_task.done():
                            close_error = (
                                asyncio.CancelledError() if close_task.cancelled()
                                else close_task.exception()
                            )
                            if close_error is None or deadline is None:
                                await close_task
                                break
                            # A failed close that retained physical owners is
                            # still this runtime's responsibility. Do not release
                            # its lifetime lock and lose the original boundary.
                            if not close_failure_reported:
                                shutdown_clean = False
                                failed = True
                                print(error_text(close_error), file=sys.stderr)
                                emit({"type": "failed", "phase": "shutdown",
                                      "error": error_text(close_error)})
                                close_failure_reported = True
                        if application.workbench_exit_ready:
                            # Core has completed necessary close, or an original
                            # physical owner's watchdog has elapsed. In both
                            # cases actual local child owners have all joined.
                            # Exit only this runtime; retained earlier failures
                            # describe any genuinely unconfirmed settlement.
                            emit({"type": "failed", "phase": "shutdown",
                                  "error": "未完成的临时收尾已丢弃，已确认数据保留；未确认的操作不自动重做。"})
                            os._exit(1)
                        # This samples physical owner completion, like the
                        # existing process joins. It never creates an application
                        # lifetime limit or a new shutdown deadline.
                        remaining = 0.005 if deadline is None else deadline - monotonic()
                        wait_seconds = remaining if remaining > 0 else 0.005
                        if close_task.done():
                            await asyncio.sleep(wait_seconds)
                        else:
                            await asyncio.wait((close_task,), timeout=wait_seconds)
                else:
                    await application.aclose()
                if application_start_task is not None:
                    with suppress(asyncio.CancelledError):
                        await application_start_task
            except Exception as exc:
                shutdown_clean = False
                failed = True
                emit({"type": "failed", "error": error_text(exc), "phase": "shutdown"})
        for signum in installed:
            loop.remove_signal_handler(signum)
        if kernel_lock is not None:
            os.close(kernel_lock)
        emit({"type": "stopped", "clean": shutdown_clean})
        if writer is not None and output_closed is not None:
            writer.close()
            with suppress(OSError):
                await output_closed
    return 1 if failed else 0


def main() -> None:
    if sys.argv[1:] == ["--wait-owner"]:
        os.close(acquire_kernel_lock(wait=True))
        return
    if sys.argv[1:]:
        raise SystemExit("unsupported desktop child arguments")
    # Keep both control descriptors private, including across subprocesses
    # inheriting stdio. Python's redirect_stdout alone cannot cover fd 1 writes
    # from native code or a child process. os.dup is non-inheritable.
    protocol_input = os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0)
    protocol_output = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), sys.stdin.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

    async def run():
        from pulsara_agent.computer_use.transport import CONTROL_LINE_BYTES, encode_frame
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=CONTROL_LINE_BYTES)
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await loop.connect_read_pipe(lambda: protocol, protocol_input)
        try:
            output, flow = await loop.connect_write_pipe(lambda: asyncio.StreamReaderProtocol(None), protocol_output)
            writer = asyncio.StreamWriter(output, flow, None, loop)

            def emit(value):
                if writer.is_closing():
                    raise BrokenPipeError
                writer.write(encode_frame(value))

            return await run_desktop_child(reader, emit, writer=writer)
        finally:
            transport.close()

    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
