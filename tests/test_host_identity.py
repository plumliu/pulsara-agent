from pathlib import Path

import pytest

from pulsara_agent.identity import is_valid_id
from pulsara_agent.workspace_identity import (
    WorkspaceUnavailable,
    HostWorkspaceInput,
    normalize_workspace_kind,
    resolve_workspace,
)
from pulsara_agent.memory.scope import (
    CTX_GLOBAL,
    MemoryDomainContext,
    workspace_context_id,
)


def test_host_workspace_project_resolution_couples_memory_domain(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    resolved = resolve_workspace(
        HostWorkspaceInput(
            workspace_kind="project",
            workspace_root=repo,
            memory_domain_id="u_test",
        )
    )

    assert resolved.workspace_kind == "project"
    assert resolved.workspace_root == repo.resolve()
    assert resolved.display_label == "repo"
    assert resolved.memory_domain == MemoryDomainContext(
        memory_domain_id="u_test",
        workspace_kind="project",
        stable_project_key=repo.resolve().as_posix(),
        workspace_label="repo",
    )
    assert resolved.workspace_context_id == workspace_context_id(repo.resolve().as_posix())
    assert resolved.workspace_context_id in resolved.memory_domain.read_context_ids
    assert resolved.memory_domain.graph_id == "graph:user/u_test"

    with pytest.raises(ValueError):
        resolve_workspace(
            HostWorkspaceInput(
                workspace_kind="project",
                workspace_root=repo,
                display_label="Repo",
                memory_domain_id="u_test",
            )
        )


def test_host_workspace_transient_resolution_uses_global_context_only(tmp_path) -> None:
    scratch = tmp_path / "scratch"

    resolved = resolve_workspace(
        HostWorkspaceInput(
            workspace_kind="transient",
            workspace_root=scratch,
            memory_domain_id="u_test",
        )
    )

    assert resolved.workspace_kind == "transient"
    assert resolved.workspace_root == scratch.resolve()
    assert resolved.cleanup_workspace_root_on_close is False
    assert resolved.display_label == "Scratch"
    assert resolved.workspace_context_id is None
    assert resolved.memory_domain.read_context_ids == frozenset({CTX_GLOBAL})
    assert is_valid_id(resolved.workspace_key, "workspace")
    assert (
        resolve_workspace(
            HostWorkspaceInput(
                workspace_kind="transient",
                workspace_root=scratch,
                memory_domain_id="u_test",
            )
        ).workspace_key
        == resolved.workspace_key
    )


def test_host_workspace_auto_transient_resolution_keeps_root_by_default(
    tmp_path,
) -> None:
    scratch_root = tmp_path / "scratch-root"

    resolved = resolve_workspace(
        HostWorkspaceInput(
            workspace_kind="transient",
            memory_domain_id="u_test",
        ),
        scratch_root=scratch_root,
    )

    assert resolved.workspace_kind == "transient"
    assert resolved.workspace_root.parent == scratch_root.resolve()
    assert resolved.workspace_root.exists()
    assert resolved.cleanup_workspace_root_on_close is False


def test_host_workspace_auto_transient_resolution_can_opt_into_cleanup(
    tmp_path,
) -> None:
    scratch_root = tmp_path / "scratch-root"

    resolved = resolve_workspace(
        HostWorkspaceInput(
            workspace_kind="transient",
            memory_domain_id="u_test",
            cleanup_workspace_root_on_close=True,
        ),
        scratch_root=scratch_root,
    )

    assert resolved.workspace_kind == "transient"
    assert resolved.workspace_root.parent == scratch_root.resolve()
    assert resolved.workspace_root.exists()
    assert resolved.cleanup_workspace_root_on_close is True


def test_host_workspace_kind_ephemeral_alias_is_removed() -> None:
    # `ephemeral` was a transient alias (legacy shim); it is now rejected everywhere.
    with pytest.raises(ValueError):
        normalize_workspace_kind("ephemeral")
    with pytest.raises(ValueError):
        MemoryDomainContext(memory_domain_id="u_test", workspace_kind="ephemeral")  # type: ignore[arg-type]


def test_host_workspace_project_requires_existing_directory(tmp_path) -> None:
    with pytest.raises(ValueError):
        resolve_workspace(HostWorkspaceInput(workspace_kind="project"))
    with pytest.raises(WorkspaceUnavailable) as missing:
        resolve_workspace(
            HostWorkspaceInput(
                workspace_kind="project", workspace_root=tmp_path / "missing"
            )
        )
    assert missing.value.observation.outcome == "MISSING"
    assert missing.value.observation.path == str((tmp_path / "missing").resolve())
    assert not (tmp_path / "missing").exists()
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceUnavailable) as unavailable:
        resolve_workspace(
            HostWorkspaceInput(workspace_kind="project", workspace_root=Path(file_path))
        )
    assert unavailable.value.observation.outcome == "UNAVAILABLE"
    assert unavailable.value.observation.path == str(file_path.resolve())
    assert file_path.read_bytes() == b"x"
