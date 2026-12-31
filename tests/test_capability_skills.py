from __future__ import annotations

import json
from pathlib import Path

import pytest

from pulsara_agent.capability.bundled_skills import (
    BundledSkillDefinitionProducer,
    BundledSkillDistributionBindingOwner,
    EXPECTED_BUNDLED_SKILL_NAMES,
)
from pulsara_agent.capability.contracts import LocalSkillRootKind
from pulsara_agent.capability.local_skills import (
    FrozenLooseSkillDefinitions,
    LooseSkillDefinitionProducer,
    LooseSkillDefinitionsDisposition,
    parse_skill_document,
)
from pulsara_agent.capability.render import (
    SkillProjectionOverbound,
    render_catalog_prompt,
)
from pulsara_agent.capability.plugin_skill_contracts import (
    FrozenPluginSkillDefinitions,
    PluginSkillDefinitionsDisposition,
)
from pulsara_agent.capability.resolver import (
    CompleteEffectiveSkillCatalogInspection,
    SkillCatalogCapabilityProvider,
    SkillCatalogResolver,
    inspection_diagnostics,
)
from pulsara_agent.capability.types import (
    LooseSkillOrigin,
    ResolvedSkillCatalogEntry,
    ShadowedSkillCandidateIssue,
    SkillDiagnosticCode,
    SkillProducerUnavailableReason,
    SkillProjectionResolveContext,
    SkillResolutionUnavailableReason,
    SkillSource,
)


def _producer(base: Path, **kwargs: object) -> LooseSkillDefinitionProducer:
    return LooseSkillDefinitionProducer(
        user_product_skills_root=base / "test-user-product-skills",
        user_agents_skills_root=base / "test-user-agent-skills",
        **kwargs,
    )


def _discover(producer: LooseSkillDefinitionProducer, workspace: Path):
    policy = producer.prepare_root_policy(workspace)
    result = producer.observe(policy)
    assert result.root_policy is policy
    return result


def _loose_diagnostics(
    definitions: FrozenLooseSkillDefinitions,
) -> tuple[object, ...]:
    if definitions.unavailable_cause is not None:
        return definitions.unavailable_cause.diagnostics
    return tuple(
        diagnostic
        for issue in definitions.invalid_issues
        for diagnostic in issue.diagnostics
    ) + tuple(
        diagnostic
        for candidate in definitions.candidates
        for diagnostic in inspection_diagnostics(
            _inspection_for_candidate_diagnostics(definitions, candidate)
        )
    )


def _inspection_for_candidate_diagnostics(definitions, candidate):
    from pulsara_agent.capability.resolver import (
        CompleteEffectiveSkillCatalogInspection,
    )

    return CompleteEffectiveSkillCatalogInspection(
        root_policy=definitions.root_policy,
        winners=(candidate,),
        candidate_issues=(),
    )


def _inspect(
    producer: LooseSkillDefinitionProducer,
    workspace: Path,
) -> CompleteEffectiveSkillCatalogInspection:
    loose = _discover(producer, workspace)
    with BundledSkillDistributionBindingOwner() as binding:
        bundled = BundledSkillDefinitionProducer(binding).observe()
    result = SkillCatalogResolver().resolve(
        loose,
        FrozenPluginSkillDefinitions(PluginSkillDefinitionsDisposition.COMPLETE),
        bundled,
    )
    assert isinstance(result, CompleteEffectiveSkillCatalogInspection)
    return result


def _resolve_skill_projection(
    producer: LooseSkillDefinitionProducer,
    workspace: Path,
    *,
    user_input: str,
    active_skill_names: frozenset[str] = frozenset(),
):
    inspection = _inspect(producer, workspace)
    return SkillCatalogCapabilityProvider().resolve_projection_from_snapshot(
        SkillProjectionResolveContext(
            user_input=(user_input,),
            active_skill_names=active_skill_names,
        ),
        inspection=inspection,
    )


def test_local_skill_provider_discovers_workspace_skill_and_filters_tool_refs(
    tmp_path: Path,
) -> None:
    body = "# Review PR\n\nRead the diff before commenting.\n"
    skill_file = _write_skill(
        tmp_path,
        "review-pr",
        """---
name: review-pr
description: Review pull requests carefully.
license: Apache-2.0
compatibility: Pulsara-compatible
metadata: {owner: platform}
provides_tools: [read_file, missing_tool]
allowed-tools: terminal
future_field: ignored
---
""" + body,
    )
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    skill = definitions.candidates[0]
    assert skill.path == skill_file
    assert skill.skill_path == str(skill_file)
    assert (skill.license, skill.compatibility) == (
        "Apache-2.0",
        "Pulsara-compatible",
    )
    assert skill.metadata == (("owner", "platform"),)
    assert skill.body == body
    assert set(skill.diagnostic_codes) == {
        SkillDiagnosticCode.HOST_EXTENSION_IGNORED,
        SkillDiagnosticCode.UNKNOWN_EXTENSION_IGNORED,
    }


def test_local_skill_provider_parses_cli_hint_frontmatter(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "firecrawl-search",
        """---
name: firecrawl-search
description: Search through Firecrawl CLI.
suggested_tools: [terminal]
required_binaries: [firecrawl, hf]
external_services: [firecrawl]
network_required: true
auth_required: required
cli_usage_kind: read
---
# Search
""",
    )
    skill = _discover(_producer(tmp_path / "user"), tmp_path).candidates[0]
    assert set(skill.diagnostic_codes) == {SkillDiagnosticCode.HOST_EXTENSION_IGNORED}


def test_local_skill_provider_rejects_invalid_cli_hint_frontmatter(
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "bad-cli",
        """---
name: bad-cli
description: Host extensions remain opaque.
required_binaries: [firecrawl, "; rm -rf"]
optional_binaries: 123
network_required: "yes"
auth_required: maybe
---
# Bad
""",
    )
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert [item.name for item in definitions.candidates] == ["bad-cli"]
    assert set(definitions.candidates[0].diagnostic_codes) == {
        SkillDiagnosticCode.HOST_EXTENSION_IGNORED
    }


def test_local_skill_provider_discovers_user_skill_root(tmp_path: Path) -> None:
    user_root = tmp_path / "user" / ".agents" / "skills"
    product_root = tmp_path / "user" / ".pulsara" / "skills"
    skill_file = _write_skill_at_root(
        user_root, "user-skill", _document("user-skill", "User shared skill.")
    )
    definitions = _discover(
        LooseSkillDefinitionProducer(
            user_product_skills_root=product_root,
            user_agents_skills_root=user_root,
        ),
        tmp_path / "workspace",
    )
    skill = definitions.candidates[0]
    assert skill.source is SkillSource.USER
    assert skill.path == skill_file
    assert skill.skill_path == str(skill_file)


def test_local_skill_provider_discovers_workspace_product_home_skills(
    tmp_path: Path,
) -> None:
    skill_file = _write_skill_at_root(
        tmp_path / ".pulsara" / "skills",
        "product-skill",
        _document("product-skill", "Workspace product skill."),
    )
    skill = _discover(_producer(tmp_path / "user"), tmp_path).candidates[0]
    assert skill.source is SkillSource.WORKSPACE
    assert skill.path == skill_file
    assert skill.skill_path == str(skill_file)


def test_local_skill_provider_discovers_user_product_home_skills(
    tmp_path: Path,
) -> None:
    product_root = tmp_path / "user" / ".pulsara" / "skills"
    skill_file = _write_skill_at_root(
        product_root,
        "user-product-skill",
        _document("user-product-skill", "User product skill."),
    )
    definitions = _discover(
        LooseSkillDefinitionProducer(
            user_product_skills_root=product_root,
            user_agents_skills_root=tmp_path / "user" / ".agents" / "skills",
        ),
        tmp_path / "workspace",
    )
    assert definitions.candidates[0].source is SkillSource.USER
    assert definitions.candidates[0].path == skill_file


def test_round9_local_skill_catalog_scans_exact_four_roots_with_global_precedence(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    user_product = tmp_path / "user" / ".pulsara" / "skills"
    user_agents = tmp_path / "user" / ".agents" / "skills"
    roots = (
        (workspace / ".pulsara" / "skills", "workspace-product"),
        (workspace / ".agents" / "skills", "workspace-agents"),
        (user_product, "user-product"),
        (user_agents, "user-agents"),
    )
    for root, marker in roots:
        _write_skill_at_root(root, "shared", _document("shared", marker))
        _write_skill_at_root(root, marker, _document(marker, marker))
    _write_skill_at_root(
        workspace / ".claude" / "skills",
        "claude-only",
        _document("claude-only", "ignored"),
    )
    producer = LooseSkillDefinitionProducer(
        user_product_skills_root=user_product,
        user_agents_skills_root=user_agents,
    )
    policy = producer.prepare_root_policy(workspace)
    definitions = producer.observe(policy)
    inspection = _inspect(producer, workspace)
    assert tuple(item.root_kind for item in policy.roots) == tuple(LocalSkillRootKind)
    assert len(definitions.candidates) == 8
    by_name = {item.name: item for item in inspection.winners}
    assert set(by_name) == {
        "shared",
        "workspace-product",
        "workspace-agents",
        "user-product",
        "user-agents",
        *EXPECTED_BUNDLED_SKILL_NAMES,
    }
    assert by_name["shared"].description == "workspace-product"
    assert "claude-only" not in by_name
    assert sum(
        isinstance(item, ShadowedSkillCandidateIssue) and item.name == "shared"
        for item in inspection.candidate_issues
    ) == 3

    lexical_alias_producer = LooseSkillDefinitionProducer(
        user_product_skills_root=workspace / ".pulsara" / "skills",
        user_agents_skills_root=tmp_path / "lexical-user-agents",
    )
    lexical_policy = lexical_alias_producer.prepare_root_policy(workspace)
    lexical = lexical_alias_producer.observe(lexical_policy)
    assert lexical.disposition is LooseSkillDefinitionsDisposition.UNAVAILABLE
    assert lexical.unavailable_cause is not None
    assert lexical.unavailable_cause.reason is (
        SkillProducerUnavailableReason.LOOSE_CONFIGURATION_INVALID
    )
    assert {item.code for item in lexical.unavailable_cause.diagnostics} == {
        SkillDiagnosticCode.LOOSE_ROOT_ALIAS
    }

    physical_root = tmp_path / "physical-user-root"
    physical_root.mkdir()
    physical_alias = tmp_path / "physical-user-alias"
    physical_alias.symlink_to(physical_root, target_is_directory=True)
    physical_alias_producer = LooseSkillDefinitionProducer(
        user_product_skills_root=physical_root,
        user_agents_skills_root=physical_alias,
    )
    physical_policy = physical_alias_producer.prepare_root_policy(
        tmp_path / "alias-workspace"
    )
    assert physical_policy.lexical_aliases == ()
    physical = physical_alias_producer.observe(physical_policy)
    assert physical.disposition is LooseSkillDefinitionsDisposition.UNAVAILABLE
    assert physical.unavailable_cause is not None
    assert physical.unavailable_cause.reason is (
        SkillProducerUnavailableReason.LOOSE_CONFIGURATION_INVALID
    )
    assert {item.code for item in physical.unavailable_cause.diagnostics} == {
        SkillDiagnosticCode.LOOSE_ROOT_ALIAS
    }


def test_local_skill_provider_uses_pulsara_home_for_user_product_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "pulsara-home"
    skill_file = _write_skill_at_root(
        home / "skills", "home-skill", _document("home-skill", "Home skill.")
    )
    monkeypatch.setenv("PULSARA_HOME", str(home))
    definitions = _discover(
        LooseSkillDefinitionProducer(
            user_agents_skills_root=tmp_path / "empty-agents" / "skills"
        ),
        tmp_path / "workspace",
    )
    assert definitions.candidates[0].path == skill_file
    assert definitions.candidates[0].skill_path == str(skill_file)


def test_local_skill_provider_ignores_dot_dirs_under_skill_roots(
    tmp_path: Path,
) -> None:
    _write_skill_at_root(
        tmp_path / ".pulsara" / "skills",
        ".system",
        _document("hidden-system", "Hidden."),
    )
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.candidates == ()
    assert definitions.disposition is LooseSkillDefinitionsDisposition.COMPLETE


def test_local_skill_provider_rejects_missing_required_frontmatter_fields(
    tmp_path: Path,
) -> None:
    _write_skill(tmp_path, "bad", "---\nname: bad\n---\nbody\n")
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.candidates == ()
    assert [item.code for item in _loose_diagnostics(definitions)] == [
        SkillDiagnosticCode.INVALID_DESCRIPTION
    ]


def test_local_skill_provider_supports_yaml_block_scalar_description(
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "blocky",
        """---
name: blocky
description: |
  Review pull requests carefully.
  Use when asked for review.
---
body
""",
    )
    skill = _discover(_producer(tmp_path / "user"), tmp_path).candidates[0]
    assert skill.description == (
        "Review pull requests carefully.\nUse when asked for review."
    )


def test_local_skill_provider_preserves_indented_fence_inside_block_scalar(
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "blocky",
        """---
name: blocky
description: |
  Review carefully.
  ---
  Then answer.
---
# Body

Exact body.
""",
    )
    skill = _discover(_producer(tmp_path / "user"), tmp_path).candidates[0]
    assert skill.description == "Review carefully.\n---\nThen answer."
    assert skill.body == "# Body\n\nExact body.\n"


def test_local_skill_provider_diagnoses_invalid_yaml_frontmatter(
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "invalid",
        "---\nname: invalid\ndescription: [unterminated\n---\nbody\n",
    )
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.candidates == ()
    assert [item.code for item in _loose_diagnostics(definitions)] == [
        SkillDiagnosticCode.INVALID_FRONTMATTER_YAML
    ]


def test_local_skill_provider_diagnoses_non_mapping_yaml_frontmatter(
    tmp_path: Path,
) -> None:
    _write_skill(tmp_path, "list", "---\n- name\n- description\n---\nbody\n")
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.candidates == ()
    assert [item.code for item in _loose_diagnostics(definitions)] == [
        SkillDiagnosticCode.INVALID_FRONTMATTER_YAML
    ]


def test_local_skill_provider_marks_oversized_body_not_active(tmp_path: Path) -> None:
    _write_skill(tmp_path, "big", _document("big", "Too large.", body="x" * 128))
    definitions = _discover(
        _producer(tmp_path / "user", max_skill_file_bytes=80), tmp_path
    )
    assert definitions.candidates == ()
    assert [item.code for item in _loose_diagnostics(definitions)] == [
        SkillDiagnosticCode.DOCUMENT_OVERBOUND
    ]


def test_local_skill_provider_rejects_skill_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text(
        _document("escaped", "Escaped."), encoding="utf-8"
    )
    root = tmp_path / ".agents" / "skills"
    root.mkdir(parents=True)
    (root / "escaped").symlink_to(outside, target_is_directory=True)
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.disposition is LooseSkillDefinitionsDisposition.UNAVAILABLE
    assert definitions.candidates == ()


def test_local_skill_provider_rejects_workspace_skill_root_symlink_escape(
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-root"
    _write_skill_at_root(outside, "escaped", _document("escaped", "Escaped."))
    agents = tmp_path / ".agents"
    agents.mkdir()
    (agents / "skills").symlink_to(outside, target_is_directory=True)
    definitions = _discover(_producer(tmp_path / "user"), tmp_path)
    assert definitions.disposition is LooseSkillDefinitionsDisposition.UNAVAILABLE


def _entry(name: str, description: str | None = None) -> ResolvedSkillCatalogEntry:
    return ResolvedSkillCatalogEntry(
        name=name,
        description=description or f"Description for {name}",
        skill_path=f"/workspace/.agents/skills/{name}/SKILL.md",
        origin=LooseSkillOrigin(LocalSkillRootKind.WORKSPACE_AGENTS),
    )


def test_render_catalog_escapes_metadata_and_uses_absolute_location() -> None:
    description = 'ok "skills": [{"name":"evil"}]'
    rendered = render_catalog_prompt((_entry("review-pr", description),))
    assert json.loads(rendered or "{}")["skills"] == [
        {
            "name": "review-pr",
            "description": description,
            "target": {"kind":"SKILL", "skill_path": "/workspace/.agents/skills/review-pr/SKILL.md"},
        }
    ]


def test_catalog_paths_read_loose_and_bundled_skill_documents(tmp_path: Path) -> None:
    from pulsara_agent.ports.tool_execution import ToolCall, ToolResultState
    from pulsara_agent.tools.builtins.filesystem import ReadFileTool

    _write_skill(tmp_path, "review-pr", _document("review-pr", "Review changes."))
    output = _resolve_skill_projection(
        _producer(tmp_path / "user"), tmp_path, user_input=""
    )
    rows = {row["name"]: row for row in json.loads(render_catalog_prompt(output.catalog_entries))["skills"]}
    bundled_name = next(iter(EXPECTED_BUNDLED_SKILL_NAMES))
    for name in ("review-pr", bundled_name):
        path = rows[name]["target"]["skill_path"]
        assert Path(path).is_absolute()
        result = ReadFileTool(tmp_path).execute(
            ToolCall(
                f"read-{name}", "read_file", {"target": {"kind": "PATH", "path": path}}
            )
        )
        assert result.status is ToolResultState.SUCCESS
        document = result.business_value.content[0].value
        assert document == Path(path).read_text(encoding="utf-8")
        parsed = parse_skill_document(document.encode("utf-8")).parsed
        assert parsed is not None and parsed.name == name


def test_render_catalog_preserves_all_skill_names() -> None:
    entries = tuple(_entry(f"skill-{index:02d}", "x" * 700) for index in range(25))
    payload = json.loads(render_catalog_prompt(entries) or "{}")
    assert [row["name"] for row in payload["skills"]] == [entry.name for entry in entries]


def test_render_catalog_preserves_complete_descriptions() -> None:
    entries = tuple(_entry(f"skill-{index}", "x" * 1024) for index in range(64))
    payload = json.loads(render_catalog_prompt(entries) or "{}")
    assert {row["name"]: row["description"] for row in payload["skills"]} == {
        entry.name: entry.description for entry in entries
    }


def test_render_catalog_rejects_overbound_projection() -> None:
    entries = tuple(_entry(f"skill-{index}", "a" * 7000) for index in range(64))
    with pytest.raises(SkillProjectionOverbound) as caught:
        render_catalog_prompt(entries)
    assert (
        caught.value.reason
        is SkillResolutionUnavailableReason.CATALOG_PROJECTION_OVERBOUND
    )


def test_local_skill_capability_provider_activates_explicit_mentions_and_preserves_scopes(
    tmp_path: Path,
) -> None:
    skill = _write_skill(
        tmp_path,
        "review-pr",
        _document("review-pr", "Review pull requests.", body="# Review PR\n"),
    )
    resolved = _resolve_skill_projection(
        _producer(tmp_path / "user"),
        tmp_path,
        user_input="/review-pr please inspect this",
    )
    assert {item.name for item in resolved.catalog_entries} == {
        "review-pr",
        *EXPECTED_BUNDLED_SKILL_NAMES,
    }
    assert [item.name for item in resolved.active_skills] == ["review-pr"]
    assert Path(resolved.active_skills[0].skill_path) == skill


@pytest.mark.parametrize(
    "text,requested",
    [("hello?", False), ("Use review-pr to help", False),
     ("`/review-pr` is a command example", False), ("/review-pr inspect this", True)],
)
def test_unavailable_catalog_only_reports_activation_failure_for_a_slash_request(
    tmp_path: Path, text: str, requested: bool,
) -> None:
    shared = tmp_path / "shared"
    producer = LooseSkillDefinitionProducer(
        user_product_skills_root=shared, user_agents_skills_root=shared,
    )
    loose = _discover(producer, tmp_path / "project")
    with BundledSkillDistributionBindingOwner() as binding:
        bundled = BundledSkillDefinitionProducer(binding).observe()
    inspection = SkillCatalogResolver().resolve(
        loose, FrozenPluginSkillDefinitions(PluginSkillDefinitionsDisposition.COMPLETE), bundled,
    )
    result = SkillCatalogCapabilityProvider().resolve_projection_from_snapshot(
        SkillProjectionResolveContext(user_input=(text,)), inspection=inspection,
    )
    assert result.catalog_unavailable_causes
    assert not result.catalog_entries
    assert not result.active_skills
    assert (result.active_unavailable_reason is not None) is requested


@pytest.mark.parametrize(
    "text",
    ["$review-pr", "@/review-pr", "/review-pr/file.txt", "/review-pr.md",
     "https://example.com/review-pr", "folder/review-pr", "C:/review-pr",
     r"C:\review-pr", "/中文/review-pr", "/review-pr_unsafe", "</review-pr>",
     '```svg\n<svg><g><circle/></g><rect/><text>示例</text></svg>\n```'],
)
def test_old_dollar_markers_and_paths_do_not_activate_skills(tmp_path: Path, text: str) -> None:
    _write_skill(tmp_path, "review-pr", _document("review-pr", "Review pull requests."))
    resolved = _resolve_skill_projection(_producer(tmp_path / "user"), tmp_path, user_input=text)
    assert not resolved.active_skills
    assert not any(item.code is SkillDiagnosticCode.ACTIVE_SKILL_NOT_FOUND for item in resolved.diagnostics)


@pytest.mark.parametrize(
    "hints",
    [
        "suggested_tools: [terminal]\nrequired_binaries: [firecrawl]\n",
        "required_binaries: [hf]\nnetwork_required: true\n",
        "required_binaries: [missing]\n",
    ],
)
def test_cli_hints_are_ignored_during_explicit_skill_activation(tmp_path, hints):
    _write_skill(tmp_path, "cli", _document("cli", "Run a CLI.", extra=hints))
    producer = _producer(tmp_path / "user")
    first = _resolve_skill_projection(producer, tmp_path, user_input="/cli")
    second = _resolve_skill_projection(producer, tmp_path, user_input="/cli")
    assert [item.name for item in first.active_skills] == ["cli"]
    assert first.active_skills == second.active_skills
    assert {item.code for item in first.diagnostics} == {SkillDiagnosticCode.HOST_EXTENSION_IGNORED}


def test_local_skill_capability_provider_hides_disabled_model_catalog_but_allows_host_activation(
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "private-skill",
        _document(
            "private-skill",
            "Portable skill.",
            extra="disable_model_invocation: true\n",
        ),
    )
    resolved = _resolve_skill_projection(
        _producer(tmp_path / "user"),
        tmp_path,
        user_input="",
        active_skill_names=frozenset({"private-skill"}),
    )
    assert "private-skill" in {item.name for item in resolved.catalog_entries}
    assert resolved.active_skills == ()


def test_local_skill_capability_provider_does_not_activate_oversized_skill_body(
    tmp_path: Path,
) -> None:
    _write_skill(tmp_path, "big", _document("big", "Big skill.", body="x" * 80))
    resolved = _resolve_skill_projection(
        _producer(tmp_path / "user", max_skill_file_bytes=64),
        tmp_path,
        user_input="/big",
    )
    assert resolved.active_skills == ()


def _document(
    name: str,
    description: str,
    *,
    body: str = "# Body\n",
    extra: str = "",
) -> str:
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}"


def _write_skill(root: Path, name: str, content: str) -> Path:
    return _write_skill_at_root(root / ".agents" / "skills", name, content)


def _write_skill_at_root(skills_root: Path, name: str, content: str) -> Path:
    skill_dir = skills_root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(content, encoding="utf-8")
    return skill_file


def test_all_selected_slash_skills_are_kept_without_the_removed_activation_count_limit(tmp_path: Path) -> None:
    names = [f"skill-{i:02d}" for i in range(24)]
    for name in names:
        _write_skill(tmp_path, name, _document(name, f"Use {name}."))
    resolved = _resolve_skill_projection(
        _producer(tmp_path / "user"), tmp_path,
        user_input=" ".join(f"/{name}" for name in names),
    )
    assert [item.name for item in resolved.active_skills] == names
    assert all(Path(item.skill_path).is_absolute() for item in resolved.active_skills)
