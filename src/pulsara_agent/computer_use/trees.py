"""Computer Use §4. Native readers supply public Nodes in depth-first order."""

from __future__ import annotations

import json
import re
from typing import Literal, NotRequired, TypedDict

from pydantic import (
    ConfigDict,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    TypeAdapter,
    with_config,
)

from pulsara_agent.identity import require_id

from .schema import _FLAGS, _ROLES


class _Rect(TypedDict):
    x: int | float
    y: int | float
    width: PositiveInt | PositiveFloat
    height: PositiveInt | PositiveFloat


class _Selection(TypedDict):
    location: NonNegativeInt
    length: NonNegativeInt


class _WindowRef(TypedDict):
    observationId: str
    index: PositiveInt


@with_config(ConfigDict(strict=True, extra="forbid", allow_inf_nan=False))
class _NativeNode(TypedDict):
    index: PositiveInt
    parent: PositiveInt | None
    window: _WindowRef | None
    previousIndex: NotRequired[PositiveInt]
    role: str
    name: str | None
    state: dict[str, bool | None]
    bounds: _Rect | None
    value: NotRequired[str | int | float | bool | None]
    nativeRole: NotRequired[str]
    identifier: NotRequired[str]
    nativeBounds: NotRequired[_Rect]
    nativeUnit: NotRequired[Literal["point", "physicalPixel", "logicalPixel"] | None]
    actions: NotRequired[list[str]]
    actionsPartial: NotRequired[bool]
    description: NotRequired[str]
    subrole: NotRequired[str]
    placeholder: NotRequired[str]
    help: NotRequired[str]
    url: NotRequired[str]
    selectionWritable: NotRequired[bool | None]
    selectedText: NotRequired[str]
    selection: NotRequired[_Selection | None]


_NODE = TypeAdapter(_NativeNode)


def public_node(row: dict, *, window_id: str | None) -> dict:
    """Validate a native row after strict JSON admission and window resolution."""
    try:
        node: dict = _NODE.validate_python(row)
    except ValueError:
        # The invalid input could contain protected text or private references.
        raise ValueError("Invalid accessibility node fields.") from None
    if node["state"].keys() - _FLAGS:
        raise ValueError("Unknown accessibility state.")
    if node["role"] not in _ROLES:
        node["role"] = "other"
    window = node.pop("window")
    if window is not None:
        require_id(window["observationId"], "observation")
    if window_id is not None:
        require_id(window_id, "desktop-window")
        if window is None:
            raise ValueError("Missing native window reference.")
    else:
        node["bounds"] = None
    node["windowId"] = window_id
    node.pop("previousIndex", None)
    node.pop("actionsPartial", None)
    if node["state"].get("secure") is True:
        permitted = (
            "index",
            "parent",
            "windowId",
            "role",
            "state",
            "bounds",
            "nativeRole",
            "subrole",
            "nativeBounds",
            "nativeUnit",
        )
        node = {key: node[key] for key in permitted if key in node}
        node["name"] = None
    return node


def validate_hierarchy(nodes: list[dict]) -> None:
    """Require one root and a contiguous preorder, including for partial reads."""
    if not nodes:
        raise ValueError("Missing accessibility root.")
    ancestors = []
    for ordinal, node in enumerate(nodes, start=1):
        parent = node["parent"]
        if node["index"] != ordinal or (parent is None) != (ordinal == 1):
            raise ValueError("Invalid accessibility row number or root.")
        if parent is not None:
            while ancestors and ancestors[-1] != parent:
                ancestors.pop()
            if not ancestors or nodes[parent - 1]["state"].get("secure") is True:
                raise ValueError("Invalid or protected accessibility parent.")
        ancestors.append(ordinal)


_MATCH_FIELDS = {"contains": "name", "action": "actions"}


def _matches(node: dict, match: dict, partial_actions: bool) -> bool | None:
    # A known mismatch rules this node out even if another field is unknown.
    result: bool | None = True
    for key, expected in match.items():
        if key == "state":
            for flag, value in expected.items():
                actual = node["state"].get(flag)
                if actual is None:
                    result = None
                elif actual is not value:
                    return False
            continue
        field = _MATCH_FIELDS.get(key, key)
        actual = node.get(field)
        if actual is None:
            result = None
        elif key in _MATCH_FIELDS:
            if expected not in actual:
                if key == "action" and partial_actions:
                    result = None
                    continue
                return False
        # JS numbers have one kind. Python bool is a subclass of int.
        elif actual != expected or isinstance(actual, bool) != isinstance(
            expected, bool
        ):
            return False
    return result


def select_matches(
    nodes: list[dict],
    match: dict,
    *,
    within_index: int | None = None,
    partial_actions: frozenset[int] = frozenset(),
) -> tuple[list[dict], bool]:
    """Return proven matches and whether all in-scope candidates were decidable.

    The caller resolves the ancestor in this sample and separately checks
    native traversal completeness. A subtree is contiguous in preorder.
    """
    matches = []
    complete = True
    inside = within_index is None
    for node in nodes:
        if not inside:
            inside = node["index"] == within_index
            continue
        if within_index is not None:
            parent = node["parent"]
            if parent is None or parent < within_index:
                break
        result = _matches(node, match, node["index"] in partial_actions)
        if result is None:
            complete = False
        elif result:
            matches.append(node)
    return matches, inside and complete


# JSON quotes C0, including CR/LF. Also keep C1, line separators and bidi
# controls supplied by an application from changing the host's row structure.
_CONTROLS = re.compile(r"[\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u206f]")


def _literal(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return _CONTROLS.sub(lambda m: f"\\u{ord(m[0]):04x}", text)


def quote_text(value: str) -> str:
    """Quote an application-supplied title or label on a single line."""
    return _literal(value)


_NEGATIVE = {
    "enabled": "disabled",
    "visible": "hidden",
    "checked": "unchecked",
    "expanded": "collapsed",
}
_TEXT = ("placeholder", "selectionWritable", "selection", "selectedText")
_DETAILS = (
    "nativeRole",
    "subrole",
    "identifier",
    "description",
    "help",
    "url",
    "actions",
)


def _rect(bounds: dict) -> str:
    return _literal([bounds[key] for key in ("x", "y", "width", "height")])


def _describe(node: dict, *, details: bool, show_window: bool) -> str:
    role, name = node["role"], node["name"]
    label = quote_text(name) if name is not None else "name=?"
    if role == "comboBox" and name is not None:
        label = f"name={label}"
    parts = [role, label]
    if (
        role == "comboBox"
        and node.get("value") is None
        and not node["state"].get("secure")
    ):
        parts.append("value=?")
    elif "value" in node:
        value = node["value"]
        if not (role == "text" and value and value == name):
            parts.append(f"value={_literal(value)}")
    for flag, value in sorted(node["state"].items()):
        if value is None:
            parts.append(f"{flag}=?")
        elif value:
            if details or flag not in ("enabled", "visible"):
                parts.append(flag)
        elif flag in _NEGATIVE:
            parts.append(_NEGATIVE[flag])
        elif details:
            parts.append(f"{flag}=false")
    if show_window:
        parts.append(f"window={node['windowId'] or '?'}")
    if node["bounds"] is not None:
        parts.append(f"bounds={_rect(node['bounds'])}")
    passive_label = (
        role == "text"
        and node.get("selectionWritable") is False
        and not node.get("selectedText")
        and node.get("selection") in (None, {"location": 0, "length": 0})
    )
    for key in _TEXT:
        if (
            not details
            and passive_label
            and key in ("selectionWritable", "selection", "selectedText")
        ):
            continue
        if node.get(key) is not None:
            parts.append(f"{key}={_literal(node[key])}")
    if details:
        for key in _DETAILS:
            if key in node:
                parts.append(f"{key}={_literal(node[key])}")
        if "nativeBounds" in node:
            parts.append(f"nativeBounds={_rect(node['nativeBounds'])}")
        if "nativeUnit" in node:
            parts.append(f"nativeUnit={_literal(node['nativeUnit'])}")
    return " ".join(parts)


def _full_row(index: int, parent: int | None, depth: int, body: str) -> str:
    row = f"[{index}] {body}"
    # Deep chains would otherwise cost quadratic space in indentation alone.
    if parent is not None:
        label = f" parent=[{parent}]"
        if depth * 2 > len(label):
            return row + label
    return "  " * depth + row


# A missing windowId inherits the selected window. Explicit null means
# the native reader could not establish ownership. Never diff across these.
_SELECTED_WINDOW = object()


def _comparable(nodes: list[dict], base: list[dict], previous: dict[int, int]) -> bool:
    # A native element may have at most one row in either sample. Never
    # assume continuity from a reused ordinal, equal title or geometry.
    return (
        previous.get(1) == 1
        and len(set(previous.values())) == len(previous)
        and all(
            type(index) is int
            and type(old) is int
            and 1 <= index <= len(nodes)
            and 1 <= old <= len(base)
            and nodes[index - 1].get("windowId", _SELECTED_WINDOW)
            == base[old - 1].get("windowId", _SELECTED_WINDOW)
            for index, old in previous.items()
        )
    )


def render_tree(
    nodes: list[dict],
    *,
    details: bool,
    base_nodes: list[dict] | None = None,
    previous: dict[int, int] | None = None,
) -> tuple[str, str]:
    """Render a full sample or an unambiguous, shorter update to a proven base.

    The caller checks target, root, options, completeness and delivery. Only
    native identity can supply a current-index to base-index correspondence.
    """
    if base_nodes and previous and not _comparable(nodes, base_nodes, previous):
        previous = None
    full = []
    changes = []
    depths = [0]
    for node in nodes:
        index, parent = node["index"], node["parent"]
        depth = 0 if parent is None else depths[parent] + 1
        depths.append(depth)
        # A subtree in app scope can start at a window-owned node. Its
        # window isn't in the application heading, even for the root row.
        show_window = "windowId" in node and (
            node["windowId"] is not None or "windowId" not in nodes[0]
        )
        body = _describe(node, details=details, show_window=show_window)
        full.append(_full_row(index, parent, depth, body))
        if not base_nodes or not previous:
            continue
        location = f"parent=[{parent}]" if parent is not None else "root"
        old = previous.get(index)
        if old is None:
            changes.append(f"+ [{index}] {body} {location}")
            continue
        before = base_nodes[old - 1]
        changed = body != _describe(before, details=details, show_window=show_window)
        moved = parent != before["parent"] or (
            parent is not None and previous.get(parent) != before["parent"]
        )
        if changed or moved or old != index:
            source = f" was=old[{old}]" if old != index else ""
            replacement = f" {body}" if changed else ""
            changes.append(f"~ [{index}]{replacement} {location}{source}")
    if base_nodes and previous:
        kept = set(previous.values())
        for node in base_nodes:
            if node["index"] not in kept:
                changes.append(f"- old[{node['index']}] parent=old[{node['parent']}]")
        if not changes:
            changes.append("No visible changes.")
        # Join only the chosen representation. Count one separator per row
        # on both sides, including the same extra final separator.
        if sum(map(len, changes)) + len(changes) < sum(map(len, full)) + len(full):
            return "diff", "\n".join(changes)
    return "full", "\n".join(full)
