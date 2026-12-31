"""Compile desktop Cells and exercise provider prefix continuity across permission changes."""

from dataclasses import replace
from datetime import timezone
from pathlib import Path
import subprocess

from markdown_it import MarkdownIt
import pytest

from pulsara_agent.capability.bundled_skills import BundledSkillDistributionBindingOwner
from pulsara_agent.capability.local_skills import LooseSkillDefinitionProducer
from pulsara_agent.capability.plugin_skill_contracts import (
    FrozenPluginSkillDefinitions,
    PluginSkillDefinitionsDisposition,
)
from pulsara_agent.conversation_kernel.capability import KernelSkillProjectionComposer
from pulsara_agent.conversation_kernel.context_sources import (
    KernelContextSourceCollector,
)
from pulsara_agent.identity import random_id
from pulsara_agent.model_input.compiler import StructuredModelInputCompiler
from pulsara_agent.primitives.permission import PermissionMode
from tests.support.model_input import (
    _canonical_facts,
    _collect_context_sources,
    _compile_and_install_append,
    _prepared_request,
    _snapshot,
    _sources,
    _user,
)
from tests.support.round3 import new_test_provider_input_continuity_owner
from tools.generate_code_mode_sdk import COMPUTER_SKILL, ROOT, TOOL_API


@pytest.fixture
def collector(tmp_path):
    with BundledSkillDistributionBindingOwner() as binding:
        composer = KernelSkillProjectionComposer(
            workspace_root=tmp_path,
            bundled_binding_owner=binding,
            plugin_definitions_provider=lambda: FrozenPluginSkillDefinitions(
                PluginSkillDefinitionsDisposition.COMPLETE
            ),
            loose_producer=LooseSkillDefinitionProducer(
                user_product_skills_root=tmp_path / "user",
                user_agents_skills_root=tmp_path / "agents",
            ),
        )
        yield KernelContextSourceCollector(
            workspace_kind="project",
            workspace_root=tmp_path,
            capability_composer=composer,
            base_system_prompt="BASE",
            display_timezone=timezone.utc,
        )


def _request(collector, snapshot, mode, *, previous=None):
    canonical = _canonical_facts(snapshot, permission_mode=mode)
    request = _prepared_request(
        snapshot,
        _sources(),
        canonical_facts=canonical,
        tool_names=("read_file", "exec_cell"),
    )
    sources = _collect_context_sources(
        collector,
        activation_subject=None,
        activation_text="",
        tool_surface=request.compile_binding.tool_surface,
        canonical_facts=canonical,
        previous_state=previous,
    )
    return replace(request, sources=sources)


@pytest.mark.parametrize("mode", list(PermissionMode))
def test_changing_permissions_keeps_the_installed_provider_prefix(collector, mode):
    compiler = StructuredModelInputCompiler()
    owner = new_test_provider_input_continuity_owner()
    initial = _user("Inspect my draft")
    first = _request(collector, _snapshot(initial), mode)
    _, installed = _compile_and_install_append(
        compiler=compiler, owner=owner, request=first
    )
    bypass = mode is PermissionMode.BYPASS_PERMISSIONS
    other = PermissionMode.READ_ONLY if bypass else PermissionMode.BYPASS_PERMISSIONS
    turn = random_id("turn")
    updated = _snapshot(
        initial, _user("Continue", sequence=2, turn_id=turn), turn_id=turn
    )
    follow = _request(collector, updated, other, previous=installed.observation_state)
    _, appended = _compile_and_install_append(
        compiler=compiler, owner=owner, request=follow
    )
    assert appended.epoch_nonce == installed.epoch_nonce
    assert appended.system_prompt == installed.system_prompt
    assert appended.tools == installed.tools
    assert appended.messages[: len(installed.messages)] == installed.messages


def _blocks(path: Path, language: str):
    return [
        token.content
        for token in MarkdownIt().parse(path.read_text(encoding="utf-8"))
        if token.type == "fence" and token.info == language
    ]


def test_sdk_declarations_and_independent_desktop_cells(tmp_path):
    pages = sorted(COMPUTER_SKILL.rglob("*.md"))
    spec = ROOT / "PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md"
    examples = [block for page in (spec, *pages) for block in _blocks(page, "js")]
    declarations = "\n".join(_blocks(TOOL_API / "write_file.md", "ts"))
    cells = tmp_path / "cells.ts"
    cells.write_text(
        declarations
        + "\n".join(
            f"async function cell{i}() {{\n{example}\n}}"
            for i, example in enumerate(examples)
        )
        + """
declare const target: PathTarget
declare const image_target: PulsaraComputer.ImageRef
declare const tool_result_target: {kind:"SESSION_ENTRY", entry_id:string}
const content = "note"
tools.write_file({target, content})
tools.write_file({target, tool_result_target})
tools.write_file({target, image_target})
const mixed = {target, content, image_target}
// @ts-expect-error text and image are mutually exclusive even through a variable
tools.write_file(mixed)
// @ts-expect-error the saved result cannot accompany an image
tools.write_file({target, tool_result_target, image_target})
// @ts-expect-error text and saved result are mutually exclusive
tools.write_file({target, content, tool_result_target})
// @ts-expect-error image items must be unwrapped to their IMAGE_REF
tools.write_file({target, image_target:{type:"image", value:image_target}})
// @ts-expect-error release always uses its original route
computer.up({key:"shift"}, {route:"system"})
// @ts-expect-error buttons cannot repeat
computer.down({button:"left"}, {repeat:true})
// @ts-expect-error system input needs an explicit window
const invalid: PulsaraComputer.FeatureCase = {method:"pressKey", scope:"app", route:"system"}
""",
        encoding="utf-8",
    )
    bundled = tmp_path / "bundled.d.ts"
    bundled.write_text(
        "\n".join(block for page in pages for block in _blocks(page, "ts")),
        encoding="utf-8",
    )
    for api in (ROOT / "computer_use/computer.d.ts", bundled):
        subprocess.run(
            [
                "node",
                ROOT / "frontend/node_modules/typescript/bin/tsc",
                "--strict",
                "--exactOptionalPropertyTypes",
                "--noEmit",
                "--target",
                "ES2022",
                "--lib",
                "ES2022",
                api,
                cells,
            ],
            cwd=tmp_path,
            check=True,
        )
