"""Project only explicitly emitted, already JSON-frozen Cell values.

QuickJS owns JSON semantics, getters, and serialization failures. This owner
preserves the frozen value's order while finding image content nodes. It never
inspects an unreported program variable or resolves a bare Target.
"""

from __future__ import annotations

import json
from collections.abc import Mapping


def _json(value, *, pretty=False):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )


def project_output_values(values, *, on_part=None):
    """Project values and optionally report consumed source objects by position."""
    parts, text_chunks = [], []

    def flush_text():
        if text_chunks:
            parts.append({"type":"text", "value":"".join(text_chunks)})
            text_chunks.clear()

    def text(value, *, separate=False):
        if separate:
            flush_text()
        text_chunks.append(value)

    for parameter_index, parameter in enumerate(values):
        if parameter_index:
            text(" ")
        if parameter["type"] == "text":
            text(parameter["value"], separate=True)
            continue
        stack = [("value", parameter["value"], 0)]
        while stack:
            operation, value, depth = stack.pop()
            if operation == "text":
                text(value)
                continue
            mapping = isinstance(value, Mapping)
            if mapping:
                kind = value.get("type")
                if kind == "image":
                    flush_text()
                    if on_part is not None:
                        on_part(value, len(parts))
                    parts.append({"type": "image", "node": dict(value)})
                    continue
                if (
                    set(value) == {"type", "value"}
                    and kind == "text"
                    and isinstance(value["value"], str)
                ):
                    text(value["value"], separate=True)
                    if on_part is not None:
                        on_part(value, len(parts))
                    continue
                if (
                    set(value) == {"type", "value"}
                    and kind == "target"
                    and isinstance(value["value"], Mapping)
                    and isinstance(value["value"].get("kind"), str)
                    and all(
                        not isinstance(item, (Mapping, list))
                        for item in value["value"].values()
                    )
                ):
                    text(_json(value["value"]) + "\n", separate=True)
                    continue
                if (
                    set(value) == {"type", "value"}
                    and kind == "object"
                    and isinstance(value["value"], Mapping)
                ):
                    if on_part is not None:
                        on_part(value, len(parts))
                    # Inside JS containers preserve the path a script can
                    # actually read (e.g. part.value.target). Render the row
                    # inline. A standalone content stream emits just the value.
                    if depth == 0:
                        stack.append(("value", value["value"], None))
                        continue
                    depth = None
                if (
                    depth is not None
                    and set(value) == {"content"}
                    and isinstance(value["content"], list)
                    and all(
                        isinstance(item, Mapping)
                        and item.get("type") in {"text", "image", "target", "object"}
                        for item in value["content"]
                    )
                ):
                    stack.extend(
                        ("value", item, depth) for item in reversed(value["content"])
                    )
                    continue
                left, right = "{", "}"
                items = list(value.items())
            elif isinstance(value, list):
                left, right = "[", "]"
                items = value
            else:
                text(_json(value))
                continue

            text(left)
            if not items:
                text(right)
                continue
            inline = depth is None
            child = None if inline else depth + 1
            indent = "" if inline else "\n" + "  " * child
            suffix = "" if inline else "\n" + "  " * depth
            stack.append(("text", suffix + right, depth))
            for index in range(len(items) - 1, -1, -1):
                key, item = items[index] if mapping else (None, items[index])
                if index < len(items) - 1:
                    stack.append(("text", ",", depth))
                stack.append(("value", item, child))
                label = "" if key is None else _json(key) + (":" if inline else ": ")
                stack.append(("text", indent + label, depth))
    flush_text()
    return tuple(parts)


def project_output_record(record):
    kind = record["kind"]
    if kind in {"log", "return"}:
        return kind, project_output_values(record["values"])
    if kind == "error":
        return "diagnostic", project_output_values(
            [{"type": "value", "value": record["error"]}]
        )
    if kind == "tool_result":
        return kind, project_output_values(
            [
                {
                    "type": "text",
                    "value": "未能交给脚本的工具结果（"
                    + record["tool_name"]
                    + "）：\n",
                },
                {"type": "value", "value": record["value"]},
            ]
        )
    raise ValueError("Cell output kind is invalid")
