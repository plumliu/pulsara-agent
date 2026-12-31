"""Public dependency boundaries, event vocabulary, and installed schema."""

from __future__ import annotations

import ast
from dataclasses import fields
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path

import psycopg
import pytest

from pulsara_agent.conversation_kernel.vocabulary import (
    COMMITTED_EVENT_DESCRIPTORS,
)
from pulsara_agent.storage.migrations.contracts import BASELINE_NAME
from pulsara_agent.storage.migrations.manifest import CONVERSATION_KERNEL_RELATIONS
from pulsara_agent.storage.schema_contract import VerifiedPostgresSchemaBinding


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "pulsara_agent"


def _production_python() -> tuple[Path, ...]:
    return tuple(
        sorted(path for path in SOURCE.rglob("*.py") if "__pycache__" not in path.parts)
    )


def _imports(path: Path) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    result: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                package = ".".join(path.parent.relative_to(SOURCE.parent).parts)
                module = resolve_name("." * node.level + module, package)
            result.append(module)
            result.extend(f"{module}.{item.name}" for item in node.names)
    return tuple(result)


def test_stage3_5_event_descriptors_and_relations_are_unique() -> None:
    assert len({item.event_type for item in COMMITTED_EVENT_DESCRIPTORS}) == len(
        COMMITTED_EVENT_DESCRIPTORS
    )
    assert len(set(CONVERSATION_KERNEL_RELATIONS)) == len(
        CONVERSATION_KERNEL_RELATIONS
    )


def test_stage3_5_production_import_graph_cannot_reach_deleted_authority() -> None:
    forbidden_roots = (
        "pulsara_agent.event",
        "pulsara_agent.event_log",
        "pulsara_agent.replay",
        "pulsara_agent.runtime",
        "pulsara_agent.projection_jobs",
        "pulsara_agent.graph",
        "pulsara_agent.jsonld",
        "pulsara_agent.ontology",
        "pulsara_agent.inspector",
        "pulsara_agent.memory.oxigraph",
        "pulsara_agent.storage.runtime_write_admission",
        "pulsara_agent.storage.session_bootstrap",
        "pulsara_agent.terminal_protocol.gateway",
        "pulsara_agent.terminal_protocol.codec",
        "pulsara_agent.terminal_client",
    )
    failures: list[str] = []
    for path in _production_python():
        for imported in _imports(path):
            if any(
                imported == root or imported.startswith(root + ".")
                for root in forbidden_roots
            ):
                failures.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert failures == []


@pytest.mark.postgres
def test_runtime_reads_one_clean_baseline_and_public_vector_extension(
    stage2_migrated_postgres_database,
) -> None:
    with psycopg.connect(stage2_migrated_postgres_database.runtime_dsn) as connection:
        assert connection.execute(
            "SELECT name FROM public.pulsara_schema_migrations"
        ).fetchall() == [(BASELINE_NAME,)]
        assert connection.execute(
            "SELECT has_table_privilege('public.pulsara_schema_migrations', 'INSERT,UPDATE,DELETE,TRUNCATE')"
        ).fetchone() == (False,)
        assert connection.execute(
            "SELECT extnamespace = 'public'::regnamespace FROM pg_extension WHERE extname='vector'"
        ).fetchone() == (True,)


def test_stage3_5_binding_has_only_the_closed_identity_fields() -> None:
    assert {item.name for item in fields(VerifiedPostgresSchemaBinding)} == {
        "database_target_fingerprint",
        "database_name",
        "database_oid",
        "normalized_search_path",
        "runtime_role",
        "server_version_num",
        "pgvector_extension_version",
        "verified_catalog_fingerprint",
        "runtime_grant_policy_fingerprint",
        "_construction_guard",
    }


def test_stage3_5_package_facades_export_real_objects_only() -> None:
    failures: list[str] = []
    for path in _production_python():
        if path.name != "__init__.py":
            continue
        relative = path.relative_to(SOURCE).parent
        module_name = "pulsara_agent" + (
            "." + ".".join(relative.parts) if relative.parts else ""
        )
        module = import_module(module_name)
        for name in getattr(module, "__all__", ()):
            if not hasattr(module, name):
                failures.append(f"{module_name}.{name}")
    assert failures == []
