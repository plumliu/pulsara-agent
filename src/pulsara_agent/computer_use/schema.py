"""Computer Use §§2–6,10. One script descriptor for the positional JS API.

The schema owns static call shapes. A valid ID, key spelling or action argument
does not prove live ownership, platform support or permission to dispatch.
"""

from __future__ import annotations

from copy import deepcopy

from jsonschema import Draft202012Validator

from pulsara_agent.identity import ID_PAYLOAD_PATTERN, IdentityKind
from pulsara_agent.primitives.name_suggestion import suggest_name


def _object(*required: str, **fields: dict) -> dict:
    return {
        "type": "object",
        "properties": fields,
        "required": list(required),
        "additionalProperties": False,
    }


def _enum(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def _union(*branches: dict) -> dict:
    # Alternatives are disjoint by type and closed fields. Stop at the first
    # match so a large valid string isn't rendered in errors for other branches.
    return {"anyOf": list(branches)}


def _ref(name: str) -> dict:
    return {"$ref": f"#/$defs/{name}"}


def _id(kind: IdentityKind) -> dict:
    # Also check length: a regex end anchor alone accepts a trailing newline.
    return {
        "type": "string",
        "pattern": f"^{kind}:{ID_PAYLOAD_PATTERN}$",
        "maxLength": len(kind) + 27,
    }


def _pair(axis: dict) -> dict:
    return {"type": "array", "items": axis, "minItems": 2, "maxItems": 2}


def _args(*items: dict, optional_last: bool = False) -> dict:
    if not items:
        return {"type": "array", "maxItems": 0}
    return {
        "type": "array",
        "prefixItems": list(items),
        "minItems": len(items) - int(optional_last),
        "maxItems": len(items),
    }


_BOOL = {"type": "boolean"}
_STRING = {"type": "string"}
_NONEMPTY = {"type": "string", "minLength": 1}
_NAME = {"type": "string", "pattern": r"\S"}
_NUMBER = {"type": "number"}
_DIMENSION = {"type": "number", "exclusiveMinimum": 0}
_UNSIGNED = {"type": "integer", "minimum": 0}
_POSITIVE = {"type": "integer", "minimum": 1}
_SCALAR = {"type": ["string", "number", "boolean"]}
_WINDOW = _id("desktop-window")
_INSTANCE = _id("desktop-instance")
_OBSERVATION = _id("observation")
_APP = _ref("AppSelector")
_FILTER = {"title": _STRING, "modal": _BOOL}
_ELEMENT = _ref("Element")
_LOCATOR = _ref("Locator")
_HIT = _ref("Hit")
_ROLES = (
    "application",
    "window",
    "dialog",
    "button",
    "link",
    "text",
    "textField",
    "textArea",
    "checkBox",
    "radioButton",
    "switch",
    "comboBox",
    "list",
    "listItem",
    "table",
    "row",
    "cell",
    "tree",
    "treeItem",
    "menuBar",
    "menu",
    "menuItem",
    "tab",
    "tabGroup",
    "slider",
    "scrollArea",
    "toolBar",
    "group",
    "image",
    "other",
)
_FLAGS = (
    "focused",
    "enabled",
    "visible",
    "selected",
    "checked",
    "expanded",
    "editable",
    "secure",
    "busy",
)
_MATCH = {
    "role": _enum(*_ROLES),
    "name": _STRING,
    "contains": _NONEMPTY,
    "value": _SCALAR,
    "identifier": _NONEMPTY,
    "nativeRole": _NONEMPTY,
    "action": _NAME,
    "state": {**_object(**dict.fromkeys(_FLAGS, _BOOL)), "minProperties": 1},
}


def _match(**extra: dict) -> dict:
    return {
        **_object(**_MATCH, **extra),
        # "within" only narrows the search. False and zero are real values.
        "anyOf": [
            {"required": [key], "properties": {key: {"not": {"const": ""}}}}
            if key in ("name", "value")
            else {"required": [key]}
            for key in _MATCH
        ],
        "not": {"required": ["name", "contains"]},
    }


_TREE = {
    "root": _ELEMENT,
    "maxDepth": _UNSIGNED,
    "maxElements": _POSITIVE,
    "includeMenus": _BOOL,
    "details": _BOOL,
}
_CAPTURE = _object(
    crop=_object(
        "x",
        "y",
        "width",
        "height",
        x={"type": "number", "minimum": 0},
        y={"type": "number", "minimum": 0},
        width=_DIMENSION,
        height=_DIMENSION,
    ),
    maxWidth=_POSITIVE,
    maxHeight=_POSITIVE,
)
_REGION = {
    **_object(
        **_TREE,
        tree={"enum": ["auto", "full", "nodes", False]},
        screenshot=_union(_BOOL, _CAPTURE),
    ),
    "not": {
        "required": ["root", "screenshot"],
        "properties": {"screenshot": {"type": "object", "required": ["crop"]}},
    },
}
_IS = _enum("present", "absent", "unique")
_PIXEL = _pair(_UNSIGNED)
_APP_TARGET = _object(
    "kind", "instanceId", kind={"const": "DESKTOP_APP"}, instanceId=_INSTANCE
)
_DEFS = {
    "AppSelector": _union(
        _NAME,
        _object("appId", appId=_id("desktop-app")),
        _object("instanceId", instanceId=_INSTANCE),
        _APP_TARGET,
        _object("platformId", platformId=_NAME),
        # The desktop (which can differ from the Kernel OS) resolves the path.
        _object(
            "path",
            path={
                "type": "string",
                "pattern": r"^(?:/|[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)",
            },
        ),
    ),
    "Selector": _union(
        _NAME,
        _object("windowId", windowId=_WINDOW),
        _APP_TARGET,
        _object(
            "kind",
            "instanceId",
            "windowId",
            kind={"const": "DESKTOP_WINDOW"},
            instanceId=_INSTANCE,
            windowId=_WINDOW,
        ),
        _object("app", "scope", app=_APP, scope={"const": "app"}),
        _object("app", app=_APP, scope={"const": "window"}, window=_object(**_FILTER)),
    ),
    "Ref": _object(
        "observationId", "index", observationId=_OBSERVATION, index=_POSITIVE
    ),
    "Match": _match(),
    "Locator": _match(within=_union(_POSITIVE, _ref("Ref"), _ref("Match"))),
    "Element": _union(_POSITIVE, _ref("Ref"), _LOCATOR),
    "Point": _union(
        _PIXEL,
        _object("pixel", "observationId", pixel=_PIXEL, observationId=_OBSERVATION),
        _object(
            "normalized",
            normalized=_pair({**_UNSIGNED, "maximum": 999}),
            observationId=_OBSERVATION,
        ),
    ),
    "Hit": _union(_ELEMENT, _ref("Point")),
    "SelectOptions": _REGION,
    "ObserveOptions": {
        **_ref("SelectOptions"),
        "if": {"required": ["tree"], "properties": {"tree": {"const": False}}},
        "then": {
            "required": ["screenshot"],
            "properties": {"screenshot": {"not": {"const": False}}},
        },
    },
    "Condition": _union(
        _object("element", element=_LOCATOR, **{"is": _IS}),
        _object("window", window=_object(**_FILTER, app=_APP), **{"is": _IS}),
        _object(
            "changed",
            "field",
            "since",
            changed=_LOCATOR,
            field=_enum("value", "name", *_FLAGS),
            since=_OBSERVATION,
        ),
        _object("foreground", foreground=_WINDOW),
    ),
    "WritableValue": _union(
        _SCALAR,
        _object("x", "y", x=_NUMBER, y=_NUMBER),
        _object("width", "height", width=_DIMENSION, height=_DIMENSION),
        _object("location", "length", location=_UNSIGNED, length=_UNSIGNED),
    ),
}

_MODIFIERS = ("primary", "cmd", "ctrl", "alt", "shift", "win", "fn")
_BUTTON = _enum("left", "right", "middle")
_ROUTE = _enum("direct", "system")
_ROUTING = _object(route=_ROUTE)
_KEYBOARD = {"route": _ROUTE, "expectFocus": _ELEMENT}
_GESTURE = {
    "route": _ROUTE,
    "button": _BUTTON,
    "modifiers": {"type": "array", "uniqueItems": True, "items": _enum(*_MODIFIERS)},
}
_CLICK = {
    **_object(**_GESTURE, count={"type": "integer", "enum": [1, 2]}, holdMs=_UNSIGNED),
    "if": {"required": ["count"], "properties": {"count": {"const": 2}}},
    "then": {"properties": {"button": {"const": "left"}}},
}
_DELTA = {
    **_object(x={"type": "integer"}, y={"type": "integer"}),
    "anyOf": [
        {"required": [axis], "properties": {axis: {"not": {"const": 0}}}}
        for axis in ("x", "y")
    ],
}
_KEY = _object("key", key={**_NONEMPTY, "not": {"pattern": r"[+\s]"}})
_MOUSE = _object("button", button=_BUTTON)
_SIGNATURES = {
    "status": _args(_object(keys=_BOOL, features=_BOOL), optional_last=True),
    "apps": _args(_object(query=_STRING, running=_BOOL), optional_last=True),
    "windows": _args(_APP, optional_last=True),
    "launch": _args(_APP),
    "select": _args(_ref("Selector"), _ref("SelectOptions"), optional_last=True),
    "show": _args(),
    "activate": _args(),
    "observe": _args(_ref("ObserveOptions"), optional_last=True),
    "pixels": _args(
        _OBSERVATION,
        _object(
            "x",
            "y",
            "width",
            "height",
            x=_UNSIGNED,
            y=_UNSIGNED,
            width=_POSITIVE,
            height=_POSITIVE,
        ),
        optional_last=True,
    ),
    "find": _args(_LOCATOR, _object(**_TREE, unique=_BOOL), optional_last=True),
    "elementAt": _args(_ref("Point")),
    "waitFor": _args(_ref("Condition"), _object("timeoutMs", timeoutMs=_UNSIGNED)),
    "actions": _args(_ELEMENT),
    "actionSchema": _args(_NAME),
    # The third position is strict JSON. The selected platform owns its precise
    # schema and must validate it again against the live control before dispatch.
    "perform": _args(_ELEMENT, _NAME, {}, optional_last=True),
    "invoke": _args(_ELEMENT),
    "setValue": _args(_ELEMENT, _ref("WritableValue")),
    "selectText": _args(
        _ELEMENT,
        _NONEMPTY,
        _object(prefix=_STRING, suffix=_STRING, mode=_enum("text", "before", "after")),
        optional_last=True,
    ),
    "move": _args(
        _union(
            _HIT,
            _object(
                "by",
                by=_pair(
                    {"type": "integer", "minimum": -(2**31), "maximum": 2**31 - 1}
                ),
            ),
        ),
        _ROUTING,
        optional_last=True,
    ),
    "click": _args(_HIT, _CLICK, optional_last=True),
    "scroll": _args(_HIT, _DELTA, _ROUTING, optional_last=True),
    "drag": _args(
        _HIT, _HIT, _object(**_GESTURE, durationMs=_POSITIVE), optional_last=True
    ),
    "typeText": _args(_STRING, _object(**_KEYBOARD), optional_last=True),
    "paste": _args(
        _NONEMPTY,
        _object(**_KEYBOARD, format=_enum("text", "html", "md")),
        optional_last=True,
    ),
    "pressKey": _args(
        _NAME, _object(**_KEYBOARD, holdMs=_UNSIGNED), optional_last=True
    ),
    "down": _union(
        _args(_KEY, _object(**_KEYBOARD, repeat=_BOOL), optional_last=True),
        _args(_MOUSE, _ROUTING, optional_last=True),
    ),
    "up": _args(_union(_KEY, _MOUSE)),
    "releaseAll": _args(),
    "handoff": _args(_NAME),
}
COMPUTER_METHODS: tuple[str, ...] = tuple(_SIGNATURES)
READ_ONLY_METHODS = frozenset(
    {
        "status",
        "apps",
        "windows",
        "observe",
        "pixels",
        "find",
        "elementAt",
        "waitFor",
        "actions",
        "actionSchema",
    }
)


def computer_parameters_schema() -> dict:
    """Only inspect args for the named method, even for large text inputs."""
    return deepcopy(
        {
            **_object(
                "method",
                "args",
                method=_enum(*COMPUTER_METHODS),
                args={"type": "array"},
            ),
            "$defs": _DEFS,
            "allOf": [
                {
                    "if": {"properties": {"method": {"const": method}}},
                    "then": {"properties": {"args": signature}},
                }
                for method, signature in _SIGNATURES.items()
            ],
        }
    )


_VALIDATOR = Draft202012Validator(computer_parameters_schema())


def _selector_hint(method: str, selector: object) -> str:
    # Describe accepted forms without quoting any user-supplied fields.
    if method == "select":
        return (
            "直接传窗口的 part.value.target 或 {windowId}，不要再包 {target}。"
            "按应用选窗用 select({app:{path}})、select({app:{appId}}) 或 select({app:{instanceId}})。"
        )
    if (
        method == "windows"
        and isinstance(selector, dict)
        and ("windowId" in selector or selector.get("kind") == "DESKTOP_WINDOW")
    ):
        return (
            "窗口 target 用于 select(target)。列出当前已选实例的窗口用 windows()，"
            "指定实例用 windows({instanceId})。"
        )
    return (
        f"computer.{method} 直接接收应用全名、{{path}}、{{appId}}、{{platformId}}、"
        "{instanceId} 或实例的 DESKTOP_APP target，不要再包 {target}。"
    )


def validate_call(arguments: dict) -> tuple[str, list]:
    """Validate without coercion, inserting defaults or acquiring desktop state."""
    # Loading the script catalog can itself initialize the Code Mode package.
    from pulsara_agent.code_mode.contracts import CodeModeError
    from pulsara_agent.code_mode.json_values import check_json

    try:
        check_json(arguments, computer=True)
    except (CodeModeError, RecursionError) as exc:
        raise ValueError(f"Invalid computer JSON arguments: {exc}") from exc

    error = next(_VALIDATOR.iter_errors(arguments), None)
    if error is not None:
        if tuple(error.path) == ("method",) and isinstance(arguments["method"], str):
            hint = suggest_name(arguments["method"], COMPUTER_METHODS)
            if hint:
                raise ValueError(f"Unknown computer method. Did you mean {hint!r}?")
        # jsonschema includes the offending value (sometimes the entire paste
        # or argument list) in most messages. Report the constraint instead.
        rule = error.validator
        if tuple(error.path) == ("args", 0) and arguments["method"] in {
            "windows",
            "launch",
            "select",
        }:
            detail = _selector_hint(arguments["method"], error.instance)
        elif rule in {"required", "additionalProperties"}:
            detail = error.message
        elif rule in {"anyOf", "not"}:
            detail = f"Check the argument form for computer.{arguments['method']}"
        elif rule == "pattern":
            detail = "Invalid string format"
        else:
            detail = f"Expected {rule}: {error.validator_value!r}"
        raise ValueError(f"Invalid computer call at {error.json_path}: {detail}")

    method, args = arguments["method"], arguments["args"]
    if method == "select" and len(args) == 2 and isinstance(args[0], dict):
        target, options = args
        app_scope = target.get("scope") == "app" or target.get("kind") == "DESKTOP_APP"
        if app_scope and options.get("screenshot", False) is not False:
            raise ValueError("A screenshot requires a window target")
    if method == "waitFor" and "changed" in args[0]:
        locator, field = args[0]["changed"], args[0]["field"]
        if (
            field in locator
            or field in locator.get("state", {})
            or (field == "name" and "contains" in locator)
        ):
            raise ValueError("A changed field cannot be used to locate the element")
    if method == "pressKey":
        # Each modifier may occur only once (§6.2). Reject impossible chords
        # before allocating a substring for every delimiter.
        if args[0].count("+") > len(_MODIFIERS):
            raise ValueError("Expected distinct modifiers followed by one key")
        *prefix, key = args[0].split("+")
        modifiers = {part.lower() for part in prefix if part.isascii()}
        if (
            not key
            or any(char.isspace() for char in key)
            or len(modifiers) != len(prefix)
            or not modifiers.issubset(_MODIFIERS)
            or (prefix and key.isascii() and key.lower() in _MODIFIERS)
        ):
            raise ValueError("Expected distinct modifiers followed by one key")
    return method, args
