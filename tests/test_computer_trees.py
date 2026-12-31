"""Computer Use §4.1 and §4.4. Samples are already in native preorder."""

from collections import Counter
from copy import deepcopy
import json

import pytest

from pulsara_agent.computer_use.trees import (
    public_node,
    quote_text,
    render_tree,
    select_matches,
    validate_hierarchy,
)
from pulsara_agent.identity import random_id

_PRIVATE = random_id("observation")


def node(index, role, name, parent=1, **fields):
    return {
        "index": index,
        "parent": parent if index > 1 else None,
        "windowId": None,
        "role": role,
        "name": name,
        "state": {},
        "bounds": None,
        **fields,
    }


def native_row(**fields):
    item = node(1, "window", "Draft")
    del item["windowId"]
    return {**item, "window": None, **fields}


def test_public_node_maps_identity_preserves_scalars_and_drops_private_fields():
    window = random_id("desktop-window")
    ref = {"observationId": random_id("observation"), "index": 2}
    bounds = {"x": -2.5, "y": 3, "width": 20, "height": 10}
    row = native_row(
        role="unrecognized\n+ [2]",
        nativeRole="Platform.Widget",
        previousIndex=2,
        window=ref,
        bounds=bounds,
        state={"enabled": None},
        value=False,
        actions=[],
    )
    original = deepcopy(row)
    result = public_node(row, window_id=window)
    assert row == original
    assert result == node(
        1,
        "other",
        "Draft",
        nativeRole="Platform.Widget",
        windowId=window,
        bounds=bounds,
        state={"enabled": None},
        value=False,
        actions=[],
    )
    assert result["value"] is False
    assert public_node(row, window_id=None)["bounds"] is None
    with pytest.raises(ValueError):
        public_node(row, window_id=ref["observationId"])


@pytest.mark.parametrize(
    "invalid",
    [
        {"index": True},
        {"previousIndex": 0},
        {"state": {"enabled": 1}},
        {"state": {"custom\n+ [2]": True}},
        {"bounds": {"x": 0, "y": 0, "width": 1, "height": 0}},
        {"nativeBounds": {"x": 0, "y": 0, "width": 1, "height": True}},
        {"value": float("inf")},
        {"value": {"location": 1}},
        {"actions": ["AXPress", None]},
        {"selection": {"location": -1, "length": 0}},
        {"selection": {"location": 0, "length": 1, "private": _PRIVATE}},
        {"window": {"observationId": random_id("image"), "index": 1}},
        {"windowId": random_id("desktop-window")},
        {"unknown": _PRIVATE},
    ],
)
def test_node_boundary_rejects_untrusted_fields_without_echoing_them(invalid):
    with pytest.raises(ValueError) as error:
        public_node(native_row(name=_PRIVATE, **invalid), window_id=None)
    assert _PRIVATE not in str(error.value)


def test_validate_hierarchy_keeps_a_single_active_path():
    root = node(1, "application", "App")
    group = node(2, "group", "A")
    sibling = node(3, "group", "B")
    child = node(4, "button", "Title", 3)
    validate_hierarchy([root, group, sibling, child])
    for invalid in (
        [],
        [root, sibling],
        [root, group, group],
        [root, {**group, "parent": None}],
        [root, {**group, "parent": 2}],
        [root, group, sibling, {**child, "parent": 2}],
        [root, group, {**sibling, "state": {"secure": True}}, child],
    ):
        with pytest.raises(ValueError):
            validate_hierarchy(invalid)


def test_literal_matches_and_optional_native_fields():
    button = node(
        2,
        "button",
        "Save .* 👋",
        actions=["Invoke.Invoke", "SelectionItem.Select"],
        nativeRole="Button",
        identifier="file.save",
        state={"enabled": True},
    )
    nodes = [
        node(1, "window", "Draft"),
        button,
        node(3, "button", "SAVE", actions=[], nativeRole="Button", identifier=""),
    ]
    locator = {
        "role": "button",
        "contains": ".* 👋",
        "action": "Invoke.Invoke",
        "nativeRole": "Button",
        "identifier": "file.save",
        "state": {"enabled": True},
    }
    assert select_matches(nodes, locator) == ([button], True)
    assert select_matches(nodes, {"role": "button", "action": "Invoke"}) == ([], True)
    assert select_matches(nodes, {"role": "button", "identifier": "File.Save"}) == (
        [],
        True,
    )
    assert select_matches(nodes, {"name": "Save"}) == ([], True)
    assert select_matches(nodes, {"contains": "save"}) == ([], True)
    assert select_matches(nodes, {"action": "Invoke.Invoke"}) == ([button], False)
    assert select_matches(nodes, {"nativeRole": "Button"}) == (nodes[1:], False)


@pytest.mark.parametrize(
    ("value", "index"), [(False, 2), (0, 3), ("", 4), (1, 5), (True, 6)]
)
def test_values_keep_json_kinds_and_known_empty_strings(value, index):
    nodes = [node(1, "window", "Draft")] + [
        node(i, "other", "", value=v)
        for i, v in enumerate([False, 0.0, "", 1.0, True], 2)
    ]
    query = {"role": "other", "name": "", "value": value}
    assert select_matches(nodes, query) == ([nodes[index - 1]], True)
    for missing in ({"value": None}, {}):
        assert select_matches(nodes + [node(7, "other", "", **missing)], query) == (
            [nodes[index - 1]],
            False,
        )


def test_three_valued_and_never_treats_uncertainty_as_a_negative():
    nodes = [
        node(1, "window", None),
        node(2, "button", "Send", state={"enabled": False, "visible": True}),
        node(3, "button", None, state={"enabled": None, "visible": False}),
    ]
    state = {"enabled": False, "visible": True}
    locator = {"state": state, "name": "Send", "role": "button"}
    assert select_matches(nodes, locator) == ([nodes[1]], True)
    assert select_matches(nodes, {"role": "button", "contains": "Send"}) == (
        [nodes[1]],
        False,
    )
    assert select_matches(nodes, {"role": "button", "state": {"enabled": False}}) == (
        [nodes[1]],
        False,
    )
    assert select_matches(nodes, {"role": "button", "state": {"checked": False}}) == (
        [],
        False,
    )


def test_within_only_considers_strict_descendants_in_this_sample():
    nodes = [
        node(1, "application", "App"),
        node(2, "group", "Title"),
        node(3, "group", "Title", 2),
        node(4, "group", "Title", 3),
        node(5, "group", "Title", 2),
        node(6, "group", "Title"),
        node(7, "group", None, 6),
    ]
    match = {"name": "Title"}
    assert select_matches(nodes, match, within_index=2) == (nodes[2:5], True)
    assert select_matches(nodes, match, within_index=3) == ([nodes[3]], True)
    assert select_matches(nodes, match, within_index=4) == ([], True)
    assert select_matches(nodes, match, within_index=6) == ([], False)
    assert select_matches(nodes, match, within_index=8) == ([], False)


def displayed_strings(text):
    """Read quoted application data without assuming field order or escaping."""
    decoder = json.JSONDecoder()
    end = 0
    for start, char in enumerate(text):
        if start >= end and char == '"':
            value, end = decoder.raw_decode(text, start)
            yield value


def changed_rows(original, updated, *, details=False):
    _, before = render_tree(original, details=details)
    _, after = render_tree(updated, details=details)
    return {
        i
        for i, (left, right) in enumerate(
            zip(before.splitlines(), after.splitlines(), strict=True), start=1
        )
        if left != right
    }


def test_compact_full_tree_keeps_focus_empty_values_and_readable_selections():
    nodes = [
        node(1, "window", "Draft"),
        node(
            2,
            "textField",
            "标题",
            state={"focused": True, "editable": True, "enabled": True},
            value="",
            placeholder="Title",
            selectionWritable=True,
            selection={"location": 0, "length": 0},
            selectedText="",
        ),
        node(3, "button", "Preview", state={"enabled": False, "visible": False}),
        node(4, "text", "未生成", value="未生成"),
        node(5, "checkBox", None, state={"checked": False, "enabled": None}, value=0),
    ]
    original = deepcopy(nodes)
    mode, text = render_tree(nodes, details=False)
    assert mode == "full"
    assert nodes == original
    for row, line in zip(nodes, text.splitlines(), strict=True):
        assert str(row["index"]) in line
        assert row["role"] in line.split()
        values = Counter(displayed_strings(line))
        if row["name"] is not None:
            assert values[row["name"]] == 1
        if "placeholder" in row:
            assert values[row["placeholder"]] == 1
            assert values[""] == 2  # Empty field and empty selection.
        for key in ("value", "selection", "selectionWritable", "selectedText"):
            if key in row and row[key] != row["name"]:
                without = deepcopy(nodes)
                del without[row["index"] - 1][key]
                assert changed_rows(nodes, without) == {row["index"]}
        for flag, value in row["state"].items():
            toggled = deepcopy(nodes)
            toggled[row["index"] - 1]["state"][flag] = not value
            assert changed_rows(nodes, toggled) == {row["index"]}


def test_window_ownership_geometry_and_native_details():
    one, two = random_id("desktop-window"), random_id("desktop-window")
    widget = node(
        3,
        "other",
        "Custom",
        2,
        windowId=one,
        bounds={"x": 4, "y": 20, "width": 160, "height": 20},
        nativeRole="AXCustom",
        subrole="Picker",
        description="Choose",
        nativeBounds={"x": -400, "y": 10, "width": 160, "height": 20},
        nativeUnit="point",
        actions=["AXPress", "AXPick"],
        identifier="tools",
        help="Change the tool",
        url="app://picker",
    )
    nodes = [
        node(1, "application", "Editor"),
        node(2, "window", "Copy", windowId=one),
        widget,
        node(4, "window", "Copy", windowId=two),
    ]
    native_strings = {
        widget[key]
        for key in (
            "nativeRole",
            "subrole",
            "description",
            "nativeUnit",
            "identifier",
            "help",
            "url",
        )
    } | set(widget["actions"])
    for details in (False, True):
        _, text = render_tree(nodes, details=details)
        for item, line in zip(nodes, text.splitlines(), strict=True):
            assert {wid for wid in (one, two) if wid in line} == (
                {item["windowId"]} if item["windowId"] else set()
            )
            visible = native_strings.intersection(displayed_strings(line))
            assert visible == (native_strings if details and item is widget else set())
        for field in ("bounds", "nativeBounds"):
            for coordinate in widget[field]:
                moved = deepcopy(nodes)
                moved[widget["index"] - 1][field][coordinate] += 1
                visible = details or field == "bounds"
                assert changed_rows(nodes, moved, details=details) == (
                    {widget["index"]} if visible else set()
                )


def test_quoted_data_cannot_introduce_rows_or_reorder_labels():
    label = '开"\\\n[4] button "OK"\r+ [8]\x00\t\x1b\x85\u2028\u2029\u202e\u2066👋'
    literal = quote_text(label)
    assert json.loads(literal) == label
    assert literal.isprintable()
    nodes = [node(1, "other", label, value=label, actions=[label], description=label)]
    _, text = render_tree(nodes, details=True)
    assert text.splitlines() == [text]
    assert list(displayed_strings(text)) == [label] * 4


def test_secure_fields_show_no_text_or_indirect_selection_data():
    protected = random_id("observation")
    row = native_row(
        role="textField",
        name=protected,
        state={"secure": True},
        value=protected,
        selectedText=protected,
        selection={"location": 0, "length": len(protected)},
        help=protected,
        description=protected,
        placeholder=protected,
        nativeRole="AXTextField",
        subrole="AXSecureTextField",
        identifier=protected,
        actions=[protected],
        url=protected,
    )
    nodes = [public_node(row, window_id=None)]
    assert nodes == [
        node(
            1,
            "textField",
            None,
            state={"secure": True},
            nativeRole="AXTextField",
            subrole="AXSecureTextField",
        )
    ]
    assert select_matches(nodes, {"value": protected}) == ([], False)
    for details in (False, True):
        _, text = render_tree(nodes, details=details)
        assert protected not in text
        unprotected = [{**nodes[0], "state": {"secure": False}}]
        assert changed_rows(nodes, unprotected, details=details) == {1}


def test_deep_trees_keep_parentage_without_recursion_or_quadratic_indentation():
    nodes = [node(i, "group", "Nested", i - 1) for i in range(1, 4097)]
    validate_hierarchy(nodes)
    _, text = render_tree(nodes, details=False)
    lines = text.splitlines()
    assert len(lines) == len(nodes)
    leaf = nodes[-1]
    assert str(leaf["index"]) in lines[-1]
    assert str(leaf["parent"]) in lines[-1]
    # One space per ancestor would already produce quadratic output.
    assert len(lines[-1]) - len(lines[-1].lstrip()) < len(nodes) - 1
    assert select_matches(nodes, {"role": "group"}, within_index=4094) == (
        nodes[-2:],
        True,
    )


def test_diff_requires_a_proven_root_and_one_to_one_same_window_correspondence():
    nodes = [
        node(1, "window", "Draft"),
        node(2, "button", "Save"),
        node(3, "button", "Save"),
    ]
    full = render_tree(nodes, details=False)
    for mapping in (
        None,
        {},
        {2: 2, 3: 3},
        {1: 1, 2: 3, 3: 3},
        {1: 1, 2: 4},
        {1: 1, 4: 3},
    ):
        assert (
            render_tree(nodes, details=False, base_nodes=nodes, previous=mapping)
            == full
        )
    base = deepcopy(nodes)
    base[2]["windowId"] = random_id("desktop-window")
    assert (
        render_tree(nodes, details=False, base_nodes=base, previous={1: 1, 2: 2, 3: 3})
        == full
    )
    mode, update = render_tree(
        nodes, details=False, base_nodes=nodes, previous={1: 1, 2: 2, 3: 3}
    )
    assert mode == "diff"
    assert 0 < len(update) < len(full[1])
    assert {row["name"] for row in nodes}.isdisjoint(displayed_strings(update))


def test_diff_preserves_identity_reparenting_focus_and_typed_changes():
    base = [
        node(1, "window", "Draft"),
        node(2, "group", "Options"),
        node(3, "checkBox", "Save", 2, value=False),
        node(4, "button", "Next", 2),
        node(5, "button", "Cancel"),
        node(6, "button", "Disabled", state={"enabled": False}),
        node(7, "text", "A long descriptive paragraph which should not repeat. " * 4),
    ]
    nodes = [
        base[0],
        base[1],
        node(3, "button", "Next", 2),
        node(4, "checkBox", "Save", 2, value=0, state={"focused": True}),
        node(5, "button", "Cancel", 2),
        node(6, "button", "Disabled", 2),
        base[6],
    ]
    before = deepcopy(base)
    previous = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 7: 7}

    def update(current):
        mode, text = render_tree(
            current, details=False, base_nodes=base, previous=previous
        )
        assert mode == "diff"
        assert len(text) < len(render_tree(current, details=False)[1])
        return text.splitlines()

    changes = update(nodes)
    assert base == before
    # §4.1 operation markers distinguish a replacement from an in-place edit.
    assert Counter(line[0] for line in changes) == {"+": 1, "-": 1, "~": 3}
    (inserted,) = (line for line in changes if line[0] == "+")
    (removed,) = (line for line in changes if line[0] == "-")
    assert nodes[5]["name"] in set(displayed_strings(inserted))
    for row, line in ((nodes[5], inserted), (base[5], removed)):
        assert str(row["index"]) in line
        assert str(row["parent"]) in line
    assert base[5]["name"] not in set(displayed_strings(removed))
    assert nodes[-1]["name"] not in set(displayed_strings("\n".join(changes)))

    altered = [line for line in changes if line[0] == "~"]
    (edited,) = (
        line for line in altered if nodes[3]["name"] in set(displayed_strings(line))
    )
    (reparented,) = (line for line in altered if str(nodes[4]["index"]) in line)
    (renumbered,) = (line for line in altered if line not in (edited, reparented))
    for row, line in (
        (nodes[2], renumbered),
        (nodes[3], edited),
        (nodes[4], reparented),
    ):
        for number in (row["index"], row["parent"], previous[row["index"]]):
            assert str(number) in line

    for key in ("value", "state"):
        changed = deepcopy(nodes)
        changed[3][key] = base[2][key]
        assert set(changes) - set(update(changed)) == {edited}


def test_diff_reverts_to_full_when_patch_would_not_save_space():
    base = [node(1, "window", "A")]
    nodes = [node(1, "window", "B")]
    mode, text = render_tree(nodes, details=False, base_nodes=base, previous={1: 1})
    assert mode == "full"
    assert list(displayed_strings(text)) == [nodes[0]["name"]]
