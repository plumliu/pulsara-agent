"""Evidence must survive the real QuickJS and provider projection boundaries."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from pulsara_agent.code_mode import CodeModeError, CodeModeHost, CodeModeToolResult
from pulsara_agent.code_mode.output import project_output_record
from pulsara_agent.computer_use.evidence import CellEvidence, SelectionEvidence
from pulsara_agent.conversation_kernel.direct_model import DirectKernelModelPort
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import LLMImagePart, LLMTextPart
from pulsara_agent.model_input.contracts import (
    CanonicalInputOriginKind,
    FrozenProviderInputItem,
    FrozenProviderInputItemKind,
)
from pulsara_agent.ports.terminal_observation import (
    CellOutputContent,
    CellOutputImageReadFailure,
)
from tests.support.images import bound_test_image
from tests.support.model_config import test_model_runtime as model_runtime
from tests.test_stage2_direct_model import _prepared_execution


class _Desktop:
    """Synthetic sampling only. Cells, input sources and compilers are real."""

    def __init__(self):
        self.selection = SelectionEvidence()
        self.epoch = object()
        self.samples = []
        self.inputs = []
        self.base = None
        data = BytesIO()
        Image.new("RGB", (3, 2), "green").save(data, "PNG")
        self.image = bound_test_image("image/png", data.getvalue(), 3, 2)

    def cell_started(self, cell_id, snapshot, cancelled):
        self.cell = CellEvidence(self.epoch)

    async def invoke(self, call):
        assert call.tool_name == "computer"
        observation_id = random_id("observation")
        self.samples.append(observation_id)
        args = call.arguments["args"]
        options = args[-1] if args and isinstance(args[-1], dict) else {}
        tree = options.get("tree", "full")
        content = [{"type": "text", "value": f"Draft {observation_id}"}]
        if tree:
            content.append({"type": "object", "value": {"index": 1, "name": "Save"}})
        image_size = None
        if options.get("screenshot"):
            image_size = (3, 2)
            content.append(
                {
                    "type": "image",
                    "value": {"kind": "IMAGE_REF", "image_ref": self.image.image_ref},
                }
            )
        self.cell.observe(
            self.selection,
            observation_id,
            content,
            observation_id=observation_id,
            tree=bool(tree),
            image_size=image_size,
            base=self.base,
        )
        return CodeModeToolResult(
            value={
                "meta": {
                    "status": "SUCCESS",
                    "tree": tree or "omitted",
                    "observationId": observation_id,
                },
                "content": content,
            }
        )

    def capture_output(self, cell_id, record):
        return self.cell.capture_output(record)

    def hold_reminder(self, cell_id):
        return None

    async def cell_finished(self, cell_id, *, success):
        self.cell = None

    async def aclose(self):
        pass

    async def prepare(self, lease):
        kind, parts = project_output_record(lease.record)
        images = []
        normalized = []
        for part in parts:
            if part["type"] == "image":
                if self.fail_load or set(part["node"]) != {"type", "value"}:
                    normalized.append({"type": "text", "value": "图片加载失败"})
                    continue
                images.append(self.image)
                part = part["node"]
            normalized.append(part)
        return CellOutputContent(
            lease.cell_id,
            lease.source_turn_id,
            lease.source_exec_attempt_id,
            lease.record_sequence,
            {"kind": kind, "content": normalized},
            tuple(images),
        )

    def run(self, source, *, fail_load=False, reject=False):
        self.fail_load = fail_load

        async def execute():
            host = CodeModeHost()
            host.set_computer_owner(self)
            host.set_output_preparer(self.prepare)
            try:
                cell = (await host.start(
                    source=source,
                    source_exec_attempt_id=random_id("attempt"),
                    turn_id=random_id("turn"),
                    snapshot=object(),
                    tool_catalog={"decide": {}, "computer": {}},
                    invoke=self.invoke,
                    decision_available=False,
                )).cell_id
                async with asyncio.timeout(15):
                    while host.find_cell_snapshot(cell):
                        lease = await host.lease_output(cell)
                        if lease is None:
                            await asyncio.sleep(0.001)
                            continue
                        if reject:
                            assert lease.computer_output is not None
                            assert self.samples[-1] in self.selection.retained()
                            await host.reject_output_delivery(
                                lease, CodeModeError("test", "refused")
                            )
                            continue
                        output = lease.content
                        assert output.storage_kind in ("return", "log"), (
                            output.storage_parts
                        )
                        self.inputs.append(
                            FrozenProviderInputItem(
                                FrozenProviderInputItemKind.TERMINAL_OBSERVATION,
                                random_id("entry"),
                                len(self.inputs) + 1,
                                output.source_turn_id,
                                output.content.parts,
                                input_origin=CanonicalInputOriginKind.CELL_OUTPUT,
                                cell_output_source=output.source,
                            )
                        )
                        await host.acknowledge_output(lease)
            finally:
                await host.aclose()

        asyncio.run(execute())

    def compile(self, *, images=True, api="openai_responses"):
        port = DirectKernelModelPort(
            model_runtime=model_runtime(
                model_id="test-pro",
                wire_api=api,
                input_modalities=("text", "image") if images else ("text",),
            )
        )
        request, _ = _prepared_execution(port, canonical_items=tuple(self.inputs))
        try:
            return request.compiled_input
        finally:
            request.surface_borrow.close()

    def visible(self, **kwargs):
        return self.selection.visible(self.inputs, self.compile(**kwargs), self.epoch)


@pytest.mark.parametrize(
    "output",
    [
        "return r.content",
        "return {content:r.content}",
        "return r",
        "console.log('other', {nested:[r]})",
        "return [{type:'object', value:{nested:r}}]",
    ],
)
def test_original_complete_occurrences_reach_actual_model(output):
    desk = _Desktop()
    desk.run("const r=await computer.select('Fixture',{screenshot:true});" + output)
    assert desk.selection.retained() == tuple(desk.samples)
    visible = desk.visible()
    assert visible.owner is desk.selection
    assert visible.snapshot == desk.samples[0]
    assert visible.tree and visible.image
    assert desk.visible() == visible


@pytest.mark.parametrize(
    "output",
    [
        "return r.content.slice(0,1)",
        "return JSON.parse(JSON.stringify(r.content))",
        "return r.content[0].value",
        "return {type:'image',value:r.content[2].value,hidden:r.content}",
        "return [r.content[0],r.content[2],r.content[1]]",
        "return [r.content[0],{...r.content[1]},r.content[2]]",
        "r.content[1].value.index=true;return r.content",
        "return r.content[2]",
        "return [new Number(1),r.content]",
    ],
)
def test_excerpt_copy_hidden_mutation_or_reordered_parts_cannot_confirm(output):
    desk = _Desktop()
    desk.run("const r=await computer.observe({screenshot:true});" + output)
    assert desk.selection.retained() == ()
    assert desk.visible() is None


@pytest.mark.parametrize("api", ["openai_chat_completions", "openai_responses"])
@pytest.mark.parametrize("failure", ["load", "read", "text_only"])
def test_actual_image_degradation_keeps_complete_tree(api, failure):
    desk = _Desktop()
    desk.run(
        "return (await computer.observe({screenshot:true})).content",
        fail_load=failure == "load",
    )
    if failure == "read":
        item = desk.inputs[0]
        image = desk.image
        unavailable = CellOutputImageReadFailure(
            image_ref=image.image_ref,
            digest=image.content_digest,
            encoded_bytes=len(image.immutable_bytes),
            media_type=image.media_type,
            width=image.width,
            height=image.height,
            reason="unavailable",
        )
        desk.inputs[0] = replace(
            item, content=(*item.content[:-2], unavailable, item.content[-1])
        )
    visible = desk.visible(images=failure != "text_only", api=api)
    assert visible.tree and not visible.image


def test_actual_input_and_output_source_are_both_required():
    desk = _Desktop()
    desk.run("return (await computer.observe({screenshot:true})).content")
    compiled = desk.compile()
    owner = desk.selection
    assert owner.visible([], compiled, desk.epoch) is None
    (item,) = desk.inputs
    wrong = replace(
        item,
        cell_output_source=replace(item.cell_output_source, cell_id=random_id("cell")),
    )
    assert owner.visible([wrong], compiled, desk.epoch) is None
    assert owner.visible([item, item], compiled, desk.epoch) is None
    (message,) = compiled.messages
    shifted = replace(message, content=tuple(reversed(message.content)))
    assert (
        owner.visible([item], replace(compiled, messages=(shifted,)), desk.epoch)
        is None
    )
    shortened = replace(item, content=(LLMTextPart("Draft"),))
    assert owner.visible([shortened], compiled, desk.epoch) is None
    assert desk.visible().image
    assert owner.visible([wrong], compiled, desk.epoch) is None
    assert SelectionEvidence().visible([item], compiled, desk.epoch) is None
    assert owner.visible([item], compiled, object()) is None
    assert not owner.retained()


def test_silent_read_does_not_advance_tree_base_and_channels_do_not_carry():
    desk = _Desktop()
    desk.run("return (await computer.observe()).content")
    first = desk.visible()
    assert first.tree and not first.image
    desk.run("await computer.observe({screenshot:true})")
    assert desk.visible() == first
    desk.base = first.snapshot
    desk.run("return (await computer.observe()).content")
    third = desk.visible()
    assert third.tree and third.snapshot == desk.samples[2]
    assert desk.selection.retained() == (third.snapshot,)
    desk.base = desk.samples[1]
    desk.run("return (await computer.observe()).content")
    assert not desk.visible().tree
    desk.base = None
    desk.run("return (await computer.observe({screenshot:true,tree:false})).content")
    image = desk.visible()
    assert image.image and not image.tree
    desk.run("return (await computer.select('Fixture',{tree:false})).content")
    binding = desk.visible()
    assert not binding.tree and not binding.image


def test_same_image_in_two_observations_does_not_choose_a_shortcut():
    desk = _Desktop()
    desk.run("""
        const a=await computer.observe({screenshot:true})
        const b=await computer.observe({screenshot:true})
        return {content:[...a.content,...b.content]}
    """)
    visible = desk.visible()
    assert visible.owner is desk.selection
    assert not visible.tree and not visible.image


def test_rejected_output_releases_the_sample_without_advancing_visibility():
    desk = _Desktop()
    desk.run("return (await computer.observe()).content")
    first = desk.visible()
    desk.run("return (await computer.observe({screenshot:true})).content", reject=True)
    assert desk.visible() == first
    assert desk.selection.retained() == (first.snapshot,)


def test_another_occurrence_of_the_same_asset_cannot_verify_this_image():
    desk = _Desktop()
    desk.run("""
        const r = await computer.observe({screenshot:true})
        return [{type:"image",value:r.content[2].value}, {content:r.content}]
    """)
    (item,) = desk.inputs
    positions = [
        i for i, part in enumerate(item.content) if isinstance(part, LLMImagePart)
    ]
    first, observed = positions
    assert item.content[first] == item.content[observed]
    image = desk.image
    parts = list(item.content)
    parts[observed] = CellOutputImageReadFailure(
        image_ref=image.image_ref,
        digest=image.content_digest,
        encoded_bytes=len(image.immutable_bytes),
        media_type=image.media_type,
        width=image.width,
        height=image.height,
        reason="unavailable",
    )
    desk.inputs[0] = replace(item, content=tuple(parts))
    visible = desk.visible()
    assert visible.tree and not visible.image


def test_silent_reselection_does_not_inherit_the_previous_confirmation():
    desk = _Desktop()
    desk.run("return (await computer.select('Fixture')).content")
    first = desk.visible()
    desk.selection = SelectionEvidence()
    desk.run("await computer.select('Fixture')")
    assert desk.visible() is None
    assert first.owner is not desk.selection
    desk.run("return (await computer.observe()).content")
    assert desk.visible().snapshot == desk.samples[-1]
