"""Private desktop-style PostgreSQL and a fail-closed dogfood tool scope."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from importlib.resources import files
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psycopg
from psycopg.conninfo import make_conninfo

from pulsara_agent.capability.bundled_inventory import CODE_MODE_SKILLS
from pulsara_agent.conversation_kernel.tool_contracts import (
    KernelToolAuthorization,
    KernelToolAuthorizationKind,
)
from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
from pulsara_agent.desktop_maintenance import stop_postgres
from pulsara_agent.desktop_runtime import prepare_database, validate_managed_postgres
from pulsara_agent.settings import LocalPostgresConfig

POSTGRES = Path(__file__).resolve().parents[2] / "desktop/resources/postgres/bin"
SKILL_DIRS = tuple(
    files("pulsara_agent").joinpath("bundled_skills", name) for name in CODE_MODE_SKILLS
)


@contextmanager
def isolated_cluster(report):
    """Follow desktop/scripts/smoke_reset.py for bootstrap, never enter maintenance/reset."""
    # A short private path fits the platform Unix socket address, including the PG suffix.
    with TemporaryDirectory(dir="/tmp", prefix="pcu-") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        desktop = home / "desktop"
        data, socket = desktop / "postgres", desktop / "socket"
        log = desktop / "postgres.log"
        for directory in (home, desktop, socket):
            directory.mkdir(mode=0o700)
        pg = LocalPostgresConfig(
            make_conninfo(
                host=str(socket), port=5432, dbname="pulsara", user="pulsara_runtime"
            ),
            make_conninfo(
                host=str(socket), port=5432, dbname="pulsara", user="pulsara_admin"
            ),
        )

        def run(binary, *args):
            result = subprocess.run(
                [POSTGRES / binary, *args], capture_output=True, text=True
            )
            if result.returncode:
                log_text = log.read_text() if log.exists() else ""
                raise RuntimeError(
                    f"{binary} failed: {result.stdout} {result.stderr} {log_text}"
                )

        with patch.dict(os.environ, PULSARA_HOME=str(home)):
            # A PGHOSTADDR, PGSERVICE or test DSN must never redirect this process.
            for key in tuple(os.environ):
                if key.startswith(("PG", "PULSARA_POSTGRES_")):
                    del os.environ[key]
            validate_managed_postgres(pg)
            run(
                "initdb",
                "-D",
                data,
                "-U",
                "pulsara_admin",
                "--auth-local=trust",
                "--auth-host=reject",
                "--encoding=UTF8",
                "--locale=C",
            )
            try:
                run(
                    "pg_ctl",
                    "start",
                    "-w",
                    "-D",
                    data,
                    "-l",
                    log,
                    "-o",
                    f"-c listen_addresses='' -k {socket} -c unix_socket_permissions=0700 "
                    "-c port=5432 -c shared_preload_libraries=pg_search",
                )
                with psycopg.connect(
                    make_conninfo(pg.admin_dsn, dbname="postgres")
                ) as connection:
                    target = connection.execute(
                        "SELECT current_setting('data_directory'), current_setting('unix_socket_directories'), "
                        "inet_server_addr(), current_database(), current_user"
                    ).fetchone()
                    if target != (
                        str(data),
                        str(socket),
                        None,
                        "postgres",
                        "pulsara_admin",
                    ):
                        raise RuntimeError("Unexpected PostgreSQL bootstrap target")
                report["cluster"] = {"data_directory": str(data), "socket": str(socket)}
                prepare_database(pg, initialize=True)
                yield root, pg
            finally:
                stop_postgres(POSTGRES, home)
                report["cluster_stopped"] = True
    report["temporary_root_removed"] = not root.exists()


def allowed(name, args, workspace):
    if name in {"computer", "manage_cell", "query_cells", "todo"}:
        return True
    if name == "exec_cell":
        return "code" in args and set(args) <= {"code", "yield_time_ms"}
    if name == "query_capabilities":
        return args.get("kind") == "SKILL"
    target = args.get("target")
    if name != "read_file" or not isinstance(target, Mapping):
        return False
    if target.get("kind") == "NEXT":
        return True
    path = target.get("path")
    if target.get("kind") != "PATH" or not isinstance(path, str):
        return False
    try:
        resolved = (workspace / path).resolve()
    except (ValueError, RuntimeError, OSError):
        return False
    return resolved == workspace / "AGENTS.md" or (
        resolved.suffix == ".md" and any(resolved.is_relative_to(d) for d in SKILL_DIRS)
    )


def restrict_tools(workspace):
    """Apply the same scope to native calls and Cell calls before production authorization."""
    authorize = DirectKernelToolPort.authorize

    async def scoped(owner, **request):
        if not allowed(request["tool_name"], request["arguments"], workspace):
            return KernelToolAuthorization(
                KernelToolAuthorizationKind.PERMISSION_DENIED,
                "fixture:scope",
                "This test permits only inline Cells, computer, Cell management, task tracking and the Code Mode and Computer Use manuals.",
            )
        return await authorize(owner, **request)

    return patch.object(DirectKernelToolPort, "authorize", scoped)
