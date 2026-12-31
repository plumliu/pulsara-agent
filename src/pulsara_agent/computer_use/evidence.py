"""Join live computer observations to explicit Cell output and actual model input.

The guest marks the original content objects while serializing log/return.
The normal Cell projector decides which objects reached the output. Only the
compiled provider messages for the requesting call establish visibility.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from weakref import WeakSet

from pulsara_agent.code_mode.output import project_output_values
from pulsara_agent.llm.input import LLMImagePart, LLMMessage
from pulsara_agent.model_input.contracts import (
    FrozenCompiledMessagePlacement,
    FrozenCompiledModelInput,
    FrozenProviderInputItem,
)
from pulsara_agent.model_input.lowering import lower_canonical_item
from pulsara_agent.ports.terminal_observation import (
    CellOutputContent,
    CellOutputSource,
    cell_output_canonical_body,
)
from pulsara_agent.ports.tool_execution import tool_json_values_equal


@dataclass(frozen=True, slots=True)
class VisibleObservation:
    owner: SelectionEvidence
    snapshot: object
    tree: bool
    image: bool


@dataclass(frozen=True, slots=True)
class _Sample:
    epoch_nonce: object
    snapshot: object
    observation_id: str
    tree: bool
    image_size: tuple[int, int] | None
    base: str | None


@dataclass(frozen=True, slots=True)
class _Confirmed:
    sample: _Sample
    source: CellOutputSource
    placement: FrozenCompiledMessagePlacement
    message: LLMMessage
    tree: bool
    image: bool

    def present_in(
        self,
        items: Sequence[FrozenProviderInputItem],
        compiled: FrozenCompiledModelInput,
    ) -> bool:
        # An installed epoch is append-only. Keep the actual immutable message,
        # since a fresh read of its image asset can fail (or recover) later.
        index = self.placement.message_ordinal
        return (
            index < len(compiled.messages)
            and compiled.message_placements[index] == self.placement
            and compiled.messages[index] == self.message
            and [
                item.source_entry_id
                for item in items
                if item.cell_output_source == self.source
            ]
            == [self.placement.origin_entry_id]
        )


@dataclass(frozen=True, slots=True)
class _Output:
    sample: _Sample
    source: CellOutputSource
    body: bytes
    image_index: int | None
    ambiguous: bool

    def confirm(
        self,
        items: Sequence[FrozenProviderInputItem],
        compiled: FrozenCompiledModelInput,
        previous: _Confirmed | None,
    ) -> _Confirmed | None:
        # An entry placement is the compiler's source binding. Searching message
        # text for a Cell or observation ID would allow user text to spoof it.
        matches = [item for item in items if item.cell_output_source == self.source]
        if len(matches) != 1:
            return None
        item = matches[0]
        if (
            not item.source_entry_id
            or cell_output_canonical_body(item.content)[0] != self.body
        ):
            return None
        placements = [
            placement
            for placement in compiled.message_placements
            if placement.origin_entry_id == item.source_entry_id
        ]
        if len(placements) != 1:
            return None
        placement = placements[0]
        message = compiled.messages[placement.message_ordinal]
        delivered = message == lower_canonical_item(item).message
        if (
            not delivered
            and message != lower_canonical_item(item, supports_images=False).message
        ):
            return None
        image = item.content[self.image_index] if self.image_index is not None else None
        pixels = (
            delivered
            and isinstance(image, LLMImagePart)
            and image.media_type == "image/png"
            and (image.width, image.height) == self.sample.image_size
        )
        tree = self.sample.tree and (
            self.sample.base is None
            or previous is not None
            and previous.placement.message_ordinal < placement.message_ordinal
            and previous.tree
            and previous.sample.observation_id == self.sample.base
        )
        return _Confirmed(
            self.sample,
            self.source,
            placement,
            message,
            tree and not self.ambiguous,
            pixels and not self.ambiguous,
        )


class SelectionEvidence:
    """Owned by one live selection, even when a window is selected again."""

    def __init__(self) -> None:
        self._confirmed: _Confirmed | None = None
        self._pending: _Output | None = None
        self._emitted: WeakSet[_ExplicitOutput] = WeakSet()

    def retained(self) -> tuple[object, ...]:
        """Native references still in use by explicit output or a comparison."""
        samples = [entry.sample.snapshot for entry in self._emitted]
        if self._pending is not None:
            samples.append(self._pending.sample.snapshot)
        if self._confirmed is not None:
            samples.append(self._confirmed.sample.snapshot)
        return tuple(samples)

    def visible(
        self,
        items: Sequence[FrozenProviderInputItem],
        compiled: FrozenCompiledModelInput,
        epoch_nonce: object,
    ) -> VisibleObservation | None:
        previous = self._confirmed
        if previous is not None and previous.sample.epoch_nonce != epoch_nonce:
            self._confirmed = previous = None
        if previous is not None and not previous.present_in(items, compiled):
            previous = None
        pending = self._pending
        if pending is not None:
            if pending.sample.epoch_nonce != epoch_nonce:
                self._pending = None
            elif (confirmed := pending.confirm(items, compiled, previous)) is not None:
                previous = self._confirmed = confirmed
                self._pending = None
        if previous is None:
            return None
        return VisibleObservation(
            self, previous.sample.snapshot, previous.tree, previous.image
        )


@dataclass(frozen=True, slots=True, weakref_slot=True, eq=False)
class _ExplicitOutput:
    owner: SelectionEvidence
    sample: _Sample
    kind: str
    header_index: int
    text: tuple[str, ...]
    image_index: int | None
    image_ref: str | None
    ambiguous: bool

    def bind(self, content: object) -> None:
        """Called on the existing accepted output lease, before releasing it."""
        if (
            not isinstance(content, CellOutputContent)
            or content.storage_kind != self.kind
        ):
            return
        parts = content.storage_parts
        end = self.header_index + len(self.text)
        if end > len(parts) or any(
            part["type"] != "text" or part["value"] != expected
            for part, expected in zip(
                parts[self.header_index : end], self.text, strict=True
            )
        ):
            return
        index = self.image_index
        if index is not None:
            if index >= len(parts):
                return
            if parts[index]["type"] == "text":
                # The image loader replaced this occurrence with a diagnostic.
                index = None
            elif parts[index]["value"]["image_ref"] != self.image_ref:
                return
        self.owner._emitted.discard(self)
        self.owner._pending = _Output(
            self.sample, content.source, content.body, index, self.ambiguous
        )


def _objects(root):
    """Follow JSON.stringify's preorder over objects and arrays in one value."""

    def children(value):
        if isinstance(value, list):
            for index, item in enumerate(value):
                yield item, value, index
        else:
            for item in value.values():
                yield item, None, None

    stack = [iter(((root, None, None),))]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
        elif isinstance(node[0], (dict, list)):
            yield node
            stack.append(children(node[0]))


def _segments(parameter, observation_id, expected):
    labels = iter(parameter["computer_parts"])
    label = next(labels, None)
    part_index = 0
    container = None
    for ordinal, (item, parent, index) in enumerate(_objects(parameter["value"])):
        if label is None:
            break
        if ordinal != label[0]:
            continue
        _, source, offset = label
        label = next(labels, None)
        if source != observation_id or parent is None:
            part_index = 0
            continue
        if offset == 0:
            start, container, part_index = index, parent, 0
        if (
            offset != part_index
            or parent is not container
            or index != start + offset
            or not tool_json_values_equal(item, expected[offset])
        ):
            part_index = 0
            continue
        part_index += 1
        if part_index == len(expected):
            yield parent[start : index + 1]
            part_index = 0


class CellEvidence:
    """Keep only the current sampling scope. Emitted records borrow it directly."""

    def __init__(self, epoch_nonce: object = None) -> None:
        self._epoch_nonce = epoch_nonce
        self._sample: _Sample | None = None

    def observe(
        self,
        owner: SelectionEvidence,
        snapshot: object,
        content: Sequence[Mapping],
        *,
        observation_id: str,
        tree: bool,
        image_size: tuple[int, int] | None = None,
        base: str | None = None,
    ) -> None:
        self._owner = owner
        self._content = content
        self._sample = _Sample(
            self._epoch_nonce, snapshot, observation_id, tree, image_size, base
        )

    def capture_output(self, record: Mapping[str, object]) -> _ExplicitOutput | None:
        sample = self._sample
        kind = record.get("kind")
        if sample is None or kind not in ("log", "return"):
            return None
        values = record["values"]
        marked = [p for p in values if p.get("computer_parts")]
        segment = next(
            (
                segment
                for p in marked
                for segment in _segments(p, sample.observation_id, self._content)
            ),
            None,
        )
        if segment is None:
            return None
        positions = []

        def consumed(part, position):
            if len(positions) < len(segment) and part is segment[len(positions)]:
                positions.append(position)

        # A nested JSON subtree may never be projected (e.g. extra properties
        # of an image node). Object identity fixes the precise image occurrence
        # even if another part in the same output references identical bytes.
        projected = project_output_values(values, on_part=consumed)
        if len(positions) != len(segment):
            return None
        start = positions[0]
        has_image = segment[-1]["type"] == "image"
        end = positions[-1] if has_image else positions[-1] + 1
        text = projected[start:end]
        if not text or any(part["type"] != "text" for part in text):
            return None
        output = _ExplicitOutput(
            self._owner,
            sample,
            kind,
            start,
            tuple(part["value"] for part in text),
            positions[-1] if has_image else None,
            segment[-1]["value"]["image_ref"] if has_image else None,
            any(
                source != sample.observation_id
                for p in marked
                for _, source, _ in p["computer_parts"]
            ),
        )
        self._owner._emitted.add(output)
        return output
