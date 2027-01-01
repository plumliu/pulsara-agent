"""Computer Use §§2–6,12. Run the same calls through the SDK and the script gate."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

from jsonschema import Draft202012Validator, ValidationError
import pytest

from pulsara_agent.computer_use.schema import (
    COMPUTER_METHODS,
    computer_parameters_schema,
    validate_call,
)
from pulsara_agent.identity import random_id

_ROOT = Path(__file__).resolve().parents[1]
_APP = random_id("desktop-app")
_INSTANCE = random_id("desktop-instance")
_WINDOW = random_id("desktop-window")
_SAMPLE = random_id("observation")
_REF = {"observationId": _SAMPLE, "index": 2}
_TARGET = {"kind": "DESKTOP_WINDOW", "instanceId": _INSTANCE, "windowId": _WINDOW}
_RECT = {"x": 0, "y": 4, "width": 1, "height": 10}
_LOCATOR = {
    "role": "button",
    "name": "保存",
    "state": {"enabled": True},
    "within": {"role": "group"},
}
_TIMEOUT = {"timeoutMs": 0}
# Exercise the full signature of every method. Appending one argument to each
# call must fail in both the declaration and the frozen script descriptor.
_CALLS = {
    "status": [{"features": True, "keys": False}],
    "apps": [{"query": "", "running": False}],
    "windows": [{"appId": _APP}],
    "launch": [{"path": r"C:\Program Files\Fixture.exe"}],
    "select": [_TARGET, {"tree": False}],
    "show": [],
    "activate": [],
    "observe": [
        {
            "root": _REF,
            "tree": "nodes",
            "details": True,
            "maxDepth": 0,
            "maxElements": 1,
            "includeMenus": False,
            "screenshot": {"maxWidth": 500, "maxHeight": 300},
        }
    ],
    "pixels": [_SAMPLE, _RECT],
    "find": [_LOCATOR, {"root": 1, "unique": True}],
    "elementAt": [{"pixel": [3, 4], "observationId": _SAMPLE}],
    "waitFor": [{"changed": _LOCATOR, "field": "value", "since": _SAMPLE}, _TIMEOUT],
    "actions": [1],
    "actionSchema": ["AXPress"],
    "perform": [_REF, "AXPress", None],
    "invoke": [_LOCATOR],
    "setValue": [1, {"location": 2, "length": 0}],
    "selectText": [1, "春🙂", {"prefix": "计划", "suffix": "\n", "mode": "before"}],
    "move": [{"by": [-(2**31), 2**31 - 1]}, {"route": "direct"}],
    "click": [
        {"normalized": [0, 999]},
        {"count": 2, "modifiers": ["shift"], "holdMs": 0},
    ],
    "scroll": [[0, 0], {"x": -1, "y": 0}, {"route": "system"}],
    "drag": [1, [5, 6], {"durationMs": 1, "button": "middle"}],
    "typeText": ["\t\n🦊", {"expectFocus": _REF}],
    "paste": ["**draft**", {"format": "md"}],
    "pressKey": ["Ctrl+sHiFt+Plus", {"holdMs": 0, "route": "direct"}],
    "down": [{"key": "shift"}, {"repeat": False, "expectFocus": _REF}],
    "up": [{"button": "right"}],
    "releaseAll": [],
    "handoff": ["请核对验证码"],
}
_OTHER_BRANCHES = [
    ("status", []),
    ("apps", []),
    ("windows", []),
    ("observe", []),
    ("windows", [{"instanceId": _INSTANCE}]),
    ("windows", [{"kind": "DESKTOP_APP", "instanceId": _INSTANCE}]),
    ("launch", [{"kind": "DESKTOP_APP", "instanceId": _INSTANCE}]),
    ("windows", [{"path": "/Applications/Fixture.app"}]),
    ("launch", [{"platformId": "org.example.Fixture"}]),
    ("select", ["Fixture"]),
    ("select", [{"windowId": _WINDOW}]),
    ("select", [{"kind": "DESKTOP_APP", "instanceId": _INSTANCE}]),
    (
        "select",
        [
            {"app": {"appId": _APP}, "scope": "app"},
            {"tree": False, "screenshot": False},
        ],
    ),
    ("select", [{"app": "Fixture", "window": {"title": "", "modal": False}}]),
    ("observe", [{"tree": False, "screenshot": {}}]),
    ("observe", [{"tree": "full", "screenshot": {"crop": {**_RECT, "width": 2.5}}}]),
    ("observe", [{"root": _LOCATOR, "screenshot": True}]),
    ("find", [{"state": {"checked": False}}]),
    ("find", [{"value": 0}]),
    ("find", [{"role": "textField", "value": "", "within": _REF}]),
    ("find", [{"contains": "草", "within": 1}]),
    ("waitFor", [{"element": _LOCATOR, "is": "absent"}, _TIMEOUT]),
    ("waitFor", [{"window": {"app": "Fixture"}, "is": "unique"}, _TIMEOUT]),
    ("waitFor", [{"foreground": _WINDOW}, _TIMEOUT]),
    ("perform", [1, "Invoke.Invoke"]),
    ("perform", [1, "Transform.Move", {"x": -20.5, "y": 30}]),
    ("setValue", [_REF, False]),
    ("setValue", [1, -0.5]),
    ("setValue", [1, ""]),
    ("setValue", [1, {"width": 1, "height": 0.5}]),
    ("setValue", [1, {"x": -1, "y": 0}]),
    ("move", [_LOCATOR]),
    ("click", [1, {"button": "right"}]),
    ("typeText", [""]),
    ("pressKey", ["shift"]),
    ("down", [{"button": "left"}, {"route": "system"}]),
    ("up", [{"key": "shift"}]),
]


def test_typescript_agrees_with_method_set_and_positional_calls(tmp_path):
    assert set(_CALLS) == set(COMPUTER_METHODS)
    lines = [
        "const names: Record<keyof PulsaraComputer.API, true> = "
        + json.dumps(dict.fromkeys(COMPUTER_METHODS, True))
        + ";"
    ]
    for method, args in [*_CALLS.items(), *_OTHER_BRANCHES]:
        values = ", ".join(json.dumps(arg) for arg in args)
        lines.append(f"computer.{method}({values});")
    for method, args in _CALLS.items():
        values = ", ".join(json.dumps(arg) for arg in [*args, None])
        lines.extend(
            [
                "// @ts-expect-error extra positional argument",
                f"computer.{method}({values});",
            ]
        )
    source = tmp_path / "calls.ts"
    source.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        [
            "node",
            _ROOT / "frontend/node_modules/typescript/bin/tsc",
            "--strict",
            "--noEmit",
            "--target",
            "ES2022",
            "--lib",
            "ES2022",
            _ROOT / "computer_use/computer.d.ts",
            source,
        ],
        cwd=tmp_path,
        check=True,
    )


def test_descriptor_validates_every_signature_and_cannot_mutate_runtime():
    schema = computer_parameters_schema()
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for method, args in _CALLS.items():
        validator.validate({"method": method, "args": args})
        extra = {"method": method, "args": [*args, None]}
        assert not validator.is_valid(extra)
        with pytest.raises(ValidationError):
            validate_call(extra)
    schema["properties"]["method"]["enum"].append("raw")
    with pytest.raises(ValidationError):
        validate_call({"method": "raw", "args": []})


@pytest.mark.parametrize(("method", "args"), [*_CALLS.items(), *_OTHER_BRANCHES])
def test_validate_call_preserves_input(method, args):
    call = {"method": method, "args": args}
    before = deepcopy(call)
    actual, positions = validate_call(call)
    assert (actual, positions) == (method, args)
    assert positions is args and call == before


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("status", [{"keys": 1}]),
        ("apps", [{"query": None}]),
        ("windows", [{"appId": _INSTANCE}]),
        ("windows", [{"appId": _APP + "\n"}]),
        ("windows", [{"appId": _APP[:-1] + "b"}]),
        ("windows", [{"platformId": "app", "path": "/app"}]),
        ("launch", [{"path": "./Fixture"}]),
        ("launch", [{"path": "https://example.org"}]),
        ("launch", [{"path": "/app", "args": []}]),
        ("select", [{"instanceId": _INSTANCE}]),
        ("select", [{"appId": _APP}]),
        ("select", [{"app": "A", "scope": "app", "window": {}}]),
        ("select", [{"app": "A", "scope": "app"}, {"screenshot": {}}]),
        ("select", [{"kind": "DESKTOP_WINDOW", "instanceId": _INSTANCE}]),
        ("select", [{**_TARGET, "windowId": _INSTANCE}]),
        ("select", ["A", {"snapshot": True}]),
        ("observe", [{"tree": True}]),
        ("observe", [{"tree": False}]),
        ("observe", [{"tree": False, "screenshot": False}]),
        ("observe", [{"root": 1, "screenshot": {"crop": _RECT}}]),
        ("observe", [{"maxDepth": -1}]),
        ("observe", [{"maxElements": 0}]),
        ("observe", [{"screenshot": {"maxHeight": 0}}]),
        ("observe", [{"screenshot": {"crop": {**_RECT, "width": -1}}}]),
        ("pixels", [_WINDOW]),
        ("pixels", [_SAMPLE, {**_RECT, "x": 1.5}]),
        ("pixels", [_SAMPLE, {**_RECT, "height": 0}]),
        ("pixels", [_SAMPLE, {**_RECT, "y": -1}]),
        ("find", [{}]),
        ("find", [{"within": 1}]),
        ("find", [{"name": ""}]),
        ("find", [{"name": "X", "contains": "X"}]),
        ("find", [{"role": "Button"}]),
        ("find", [{"state": {}}]),
        ("find", [{"state": {"checked": None}}]),
        ("find", [{"role": "button", "within": {"role": "list", "within": 1}}]),
        ("find", [_REF]),
        ("find", [_LOCATOR, {"tree": "nodes"}]),
        ("elementAt", [1]),
        ("elementAt", [{"pixel": [1, 2]}]),
        ("elementAt", [{"normalized": [1000, 0]}]),
        ("elementAt", [[1.5, 2]]),
        ("elementAt", [[1, 2, 3]]),
        ("elementAt", [[0, -1]]),
        ("waitFor", [{"element": _LOCATOR}]),
        ("waitFor", [{"element": 1}, _TIMEOUT]),
        ("waitFor", [{"window": {}, "foreground": _WINDOW}, _TIMEOUT]),
        ("waitFor", [{"foreground": _WINDOW}, {"timeoutMs": -1}]),
        (
            "waitFor",
            [{"changed": _LOCATOR, "field": "enabled", "since": _SAMPLE}, _TIMEOUT],
        ),
        (
            "waitFor",
            [
                {"changed": {"contains": "x"}, "field": "name", "since": _SAMPLE},
                _TIMEOUT,
            ],
        ),
        ("actions", [0]),
        ("actions", [{**_REF, "name": "x"}]),
        ("actionSchema", [""]),
        ("perform", [1]),
        ("perform", [1, " "]),
        ("perform", [1, {"name": "AXPress"}]),
        ("invoke", [True]),
        ("invoke", [{"observationId": _WINDOW, "index": 1}]),
        ("setValue", [1, None]),
        ("setValue", [1, {"x": 1, "height": 2}]),
        ("setValue", [1, {"location": 0, "length": 0.5}]),
        ("selectText", [1, ""]),
        ("selectText", [1, "ok", {"mode": "all"}]),
        ("move", [{"by": [2**31, 1]}]),
        ("move", [{"by": [1, -(2**31) - 1]}]),
        ("move", [{"by": [1, 2], "normalized": [2, 3]}]),
        ("click", [1, {"count": 2, "button": "middle"}]),
        ("click", [1, {"count": True}]),
        ("click", [1, {"holdMs": -1}]),
        ("click", [1, {"modifiers": ["ctrl", "ctrl"]}]),
        # A typo must fail even when its arguments fit the intended method.
        ("cick", _CALLS["click"]),
        ("scroll", [1, {}]),
        ("scroll", [1, {"x": 0, "y": 0}]),
        ("scroll", [1, {"y": 1.5}]),
        ("drag", [1, 2, {"durationMs": 0}]),
        ("drag", [1, 2, {"count": 1}]),
        ("typeText", [1]),
        ("typeText", ["a", {"format": "text"}]),
        ("paste", [""]),
        ("paste", ["a", {"format": "markdown"}]),
        ("pressKey", ["ctrl+CTRL+S"]),
        ("pressKey", ["control+s"]),
        ("pressKey", ["a+b"]),
        ("pressKey", ["ctrl+shift"]),
        ("pressKey", ["ctrl+"]),
        ("pressKey", ["a b"]),
        ("down", [{"button": "left", "key": "A"}]),
        ("down", [{"key": "ctrl+A"}]),
        ("down", [{"button": "left"}, {"repeat": False}]),
        ("down", [{"button": "left"}, {"expectFocus": 1}]),
        ("up", [{"button": "left", "route": "direct"}]),
        ("up", [{"key": "A\n"}]),
        ("handoff", [" \n"]),
    ],
)
def test_invalid_positions_branches_and_domains(method, args):
    with pytest.raises(ValidationError):
        validate_call({"method": method, "args": args})


def test_diagnostics_identify_invalid_arguments_without_echoing_document_values():
    def diagnostic(method, args):
        with pytest.raises(ValidationError) as failure:
            validate_call({"method": method, "args": args})
        return failure.value.path, failure.value.message

    first, second = "first document", "second document"
    arity = diagnostic("paste", [first, {}, 1])
    assert arity == diagnostic("paste", [second, {}, 1])
    value = diagnostic("setValue", [3, {"text": first}])
    assert value == diagnostic("setValue", [3, {"text": second}])
    assert value != arity


@pytest.mark.parametrize(
    "method,args,location",
    [
        (
            "select",
            [{"kind": "DESKTOP_WINDOW", "windowId": _WINDOW}],
            (0, "instanceId"),
        ),
        ("select", [{"windowId": _WINDOW, "screenshot": True}], (0, "screenshot")),
        ("select", [{"app": _TARGET}], (0, "app", "windowId")),
        (
            "select",
            [{"app": "Editor", "scope": "app"}, {"screenshot": True}],
            (1, "screenshot"),
        ),
        ("observe", [_TARGET], (0, "windowId")),
        ("windows", [_TARGET], (0, "windowId")),
        ("select", [{"app": {"path": "relative"}}], (0, "app", "path")),
        ("select", [{"app": "Editor", "window": {"modal": 1}}], (0, "window", "modal")),
        (
            "observe",
            [{"root": 1, "screenshot": {"crop": _RECT}}],
            (0, "screenshot", "crop"),
        ),
        (
            "observe",
            [{"screenshot": {"crop": {**_RECT, "width": 0}}}],
            (0, "screenshot", "crop", "width"),
        ),
        ("find", [{"within": {"index": 1}}], (0, "within", "observationId")),
        ("click", [{"normalized": [0, 1000]}], (0, "normalized", 1)),
        ("click", [1, {"count": 2, "button": "right"}], (1, "button")),
        ("down", [{"button": "left"}, {"repeat": True}], (1, "repeat")),
        (
            "down",
            [{"key": "a"}, {"expectFocus": {"state": {"busy": None}}}],
            (1, "expectFocus", "state", "busy"),
        ),
        ("drag", [1, {"role": "button", "durationMs": 50}], (1, "durationMs")),
        ("waitFor", [{"element": _LOCATOR, "timeoutMs": 1}], (0, "timeoutMs")),
        ("waitFor", [{"window": {}, "element": _LOCATOR}, _TIMEOUT], (0,)),
        ("waitFor", [{"window": {}}], (1,)),
        (
            "waitFor",
            [{"changed": _LOCATOR, "field": "enabled", "since": _SAMPLE}, _TIMEOUT],
            (0, "changed", "state", "enabled"),
        ),
        ("paste", ["text", {}, 1], (2,)),
    ],
)
def test_diagnostic_locates_the_invalid_argument_without_rewriting(
    method, args, location
):
    call = {"method": method, "args": args}
    original = deepcopy(call)
    with pytest.raises(ValidationError) as rejected:
        validate_call(call)
    assert tuple(rejected.value.absolute_path) == ("args", *location)
    assert call == original


@pytest.mark.parametrize(
    "value",
    [
        {"__proto__": {}},
        {"inner": [{"constructor": "x"}]},
        {"prototype": True},
        {"\udfff": 0},
        {"key": "\ud800"},
        "x\x00",
        {1: "value"},
        object(),
        (1, 2),
        float("nan"),
        float("inf"),
        -(2**53),
        float(2**53),
    ],
)
def test_open_action_argument_still_requires_strict_json(value):
    with pytest.raises(ValidationError):
        validate_call({"method": "perform", "args": [1, "AXValue.Set", value]})


def test_invalid_envelopes_and_cycles_never_dispatch():
    cycle = []
    cycle.append(cycle)
    for call in [
        {},
        {"method": "show"},
        {"method": "show", "args": {}, "session": "a"},
        {"method": "show", "args": [], "cellId": "other"},
        {"method": "show", "args": cycle},
        {"method": "raw", "args": []},
        {"method": "click", "args": [1], "__proto__": {}},
    ]:
        with pytest.raises(ValidationError):
            validate_call(call)
