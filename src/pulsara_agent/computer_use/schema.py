"""Computer Use §§2–6,10. One script descriptor for the positional JS API.

The schema owns static call shapes. A valid ID, key spelling or action argument
does not prove live ownership, platform support or permission to dispatch.
"""

from __future__ import annotations

from copy import deepcopy
from itertools import groupby
import json

from jsonschema import Draft202012Validator, ValidationError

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


def _down_signature(value: dict) -> dict | None:
    keys = value.keys() & {"key", "button"}
    if len(keys) == 1:
        return next(
            branch
            for branch in _SIGNATURES["down"]["anyOf"]
            if keys <= branch["prefixItems"][0]["properties"].keys()
        )
    return None


def _specific(error: ValidationError) -> ValidationError:
    """Follow the validator's failed alternatives, never re-validate or repair input.

    Ignore mismatched types and discriminators, prefer the shape with the
    fewest unrelated keys, then missing fields. Locator and delta anyOf clauses
    constrain one object, so their individual required errors are misleading.
    """
    if error.validator != "anyOf" or "properties" in error.schema:
        return error
    # Overloaded positional arguments have a discriminator in the first
    # argument. A bad mouse option should never produce a keyboard diagnosis.
    if error.schema == _SIGNATURES["down"]:
        if not error.instance or not isinstance(error.instance[0], dict):
            return error
        signature = _down_signature(error.instance[0])
        for child in error.context:
            if error.validator_value[child.schema_path[0]] == signature:
                return _specific(child)
        return error
    choices = []
    for _, group in groupby(error.context, key=lambda e: e.schema_path[0]):
        errors = list(group)
        if any(
            (not e.path and e.validator == "type")
            or (e.validator == "const" and tuple(e.path) in {("kind",), ("scope",)})
            for e in errors
        ):
            continue
        extra = next(
            (e for e in errors if not e.path and e.validator == "additionalProperties"),
            None,
        )
        unknown = 0
        if extra:
            fields = extra.schema["properties"]
            unknown = len(extra.instance.keys() - fields.keys())
            if unknown == len(extra.instance) and not suggest_name(
                next(iter(extra.instance)), fields
            ):
                continue
        first = _specific(extra if extra is not None else errors[0])
        if (
            first.validator == "anyOf"
            and not first.schema.get("properties")
            and first.absolute_path == error.absolute_path
        ):
            continue
        missing = sum(not e.path and e.validator == "required" for e in errors)
        choices.append(((unknown, missing), first))
    if not choices:
        return error
    rank, best = min(choices, key=lambda pair: pair[0])
    for other_rank, other in choices:
        if other_rank == rank and (
            other.absolute_path != best.absolute_path
            or other.validator != best.validator
            or other.validator_value != best.validator_value
            or (
                best.validator == "additionalProperties" and other.schema != best.schema
            )
        ):
            return error
    return best


_WINDOW_CAPTURE_HINT = (
    "应用范围不能截图。请用 select({windowId}, {screenshot:true}) 选择具体窗口。"
)


def _app_scope(target: dict) -> bool:
    return target.get("scope") == "app" or target.get("kind") == "DESKTOP_APP"


def _argument_hint(
    method: str, index: int, value: dict
) -> tuple[tuple[str | int, ...], str] | None:
    """Explain boundary mistakes that cannot be attributed to one union branch."""
    path = ("args", index)
    spec = _down_signature(value) if method == "down" else _SIGNATURES[method]
    signature = spec.get("prefixItems", []) if spec else []
    if index < len(signature) - 1:
        options = signature[-1]
        if "$ref" in options:
            options = _DEFS[options["$ref"].split("/")[-1]]
        moved = [key for key in options.get("properties", {}) if key in value]
        if moved:
            if (
                method == "select"
                and "screenshot" in moved
                and value["screenshot"] is not False
                and _app_scope(value)
            ):
                return (*path, "screenshot"), _WINDOW_CAPTURE_HINT
            example = ""
            if method == "select":
                selector = "{windowId}" if "windowId" in value else "target"
                fields = (
                    "screenshot:true"
                    if moved == ["screenshot"] and value["screenshot"] is True
                    else ", ".join(moved)
                )
                example = f"例如 select({selector}, {{{fields}}})。"
            if method == "waitFor":
                example = "用 waitFor(condition, {timeoutMs})。"
            return (*path, moved[0]), (
                f"{'、'.join(moved)} 应放在第 {len(signature)} 个参数 $.args[{len(signature) - 1}]。{example}"
            )
    if method == "observe":
        for key in ("target", "windowId", "instanceId", "app", "window", "scope"):
            if key in value:
                return (
                    (*path, key),
                    "observe(options) 读取当前选择。切换目标并读取请用 select(target, options)。",
                )
    if index or method not in {"select", "windows", "launch"}:
        return None
    if method != "select":
        if "windowId" in value or value.get("kind") == "DESKTOP_WINDOW":
            return (
                (*path, "windowId" if "windowId" in value else "kind"),
                f"窗口 target 用于 select(target)。指定应用实例用 {method}({{instanceId}})。",
            )
        if "app" in value or "target" in value:
            return (
                (*path, "app" if "app" in value else "target"),
                f"直接传应用全名、{{path}}、{{appId}}、{{platformId}}、{{instanceId}} 或应用 target 给 {method}。",
            )
        return None
    if "target" in value:
        return (*path, "target"), "直接传 select(part.value.target)，无需再包一层。"
    if "windowId" in value and "app" in value:
        return (
            (*path, "windowId"),
            "已有窗口 ID 时只用 select({windowId})。按应用筛选窗口用 select({app,window})。",
        )
    if {"windowId", "instanceId"} <= value.keys() and "kind" not in value:
        return (
            (*path, "kind"),
            "请直接用 select(part.value.target) 保留完整身份，或只用 select({windowId})。",
        )
    if "kind" in value:
        kind = value["kind"]
        if kind not in ("DESKTOP_APP", "DESKTOP_WINDOW"):
            return (*path, "kind"), "请原样传 DESKTOP_APP 或 DESKTOP_WINDOW 的 target。"
        if kind == "DESKTOP_APP" and "windowId" in value:
            return (
                (*path, "windowId"),
                "应用 target 不带窗口。选具体窗口用 select({windowId})。",
            )
    elif "windowId" not in value and "app" not in value:
        for key in ("path", "platformId", "appId", "instanceId"):
            if key in value:
                return (
                    (*path, key),
                    f"应用条件放在 app 中，用 select({{app:{{{key}}}}})。",
                )
    if "scope" in value and value["scope"] not in ("window", "app"):
        return (*path, "scope"), '请选择 "app" 或 "window"。默认按窗口选择。'
    if value.get("scope") == "app" and "window" in value:
        return (
            (*path, "window"),
            'scope:"app" 不能筛选窗口。选窗用 select({app,window})。',
        )
    return None


def _diagnostic(
    error: ValidationError, arguments: dict
) -> tuple[tuple[str | int, ...], str]:
    # Identify fields and positions without echoing values. The validator's
    # default message can include an entire document or pasted text.
    method = arguments.get("method")
    if tuple(error.path) == ("method",):
        hint = (
            suggest_name(method, COMPUTER_METHODS) if isinstance(method, str) else None
        )
        return (
            tuple(error.absolute_path),
            f"未知方法。请检查是否要用 {hint}。"
            if hint
            else "请使用已声明的 computer 方法。",
        )
    error = _specific(error)
    path = tuple(error.absolute_path)
    if len(path) == 2 and path[0] == "args" and isinstance(error.instance, dict):
        if hint := _argument_hint(method, path[1], error.instance):
            return hint
    if (
        path[-1:] == ("app",)
        and isinstance(error.instance, dict)
        and "windowId" in error.instance
    ):
        return (
            *path,
            "windowId",
        ), "app 接收应用条件。选窗用 select({windowId})，指定实例用 app:{instanceId}。"
    rule, expected = error.validator, error.validator_value
    value = error.instance
    if rule == "required":
        missing = [k for k in expected if k not in value]
        field = missing[0]
        if field == "screenshot":
            return (
                (*path, "screenshot"),
                "tree:false 时请同时请求 screenshot:true，或保留控件树。",
            )
        if method == "select" and value.get("kind") == "DESKTOP_WINDOW":
            return (
                (*path, field),
                f"完整窗口 target 缺少 {'、'.join(missing)}。直接传 part.value.target，或只用 select({{windowId}})。",
            )
        if field == "observationId" and "index" in value:
            return (
                (*path, "observationId"),
                "显式引用需 {observationId,index}。使用当前树时可直接传正整数序号。",
            )
        if field == "observationId" and "pixel" in value:
            return (
                (*path, "observationId"),
                "需要截图的 observationId。使用当前截图时可直接传 [x,y]。",
            )
        return (*path, field), f"缺少必填字段 {'、'.join(missing)}。"
    if rule == "additionalProperties":
        fields = error.schema["properties"]
        key = next(k for k in value if k not in fields)
        selector = method == "select" and path == ("args", 0)
        if key.isprintable():
            path = (*path, key)
        if selector:
            if suggestion := suggest_name(key, _REGION["properties"]):
                return (
                    path,
                    f"选择器不接受此字段。若要使用 {suggestion}，请放入第二个参数 $.args[1]。",
                )
        if suggestion := suggest_name(key, fields):
            return path, f"存在未知字段。请检查是否要用 {suggestion}。"
        return path, "存在多余字段。可用字段为 " + "、".join(fields) + "。"
    if rule in ("minItems", "maxItems"):
        if path == ("args",):
            if method == "waitFor" and len(value) == 1:
                return ("args", 1), "缺少等待选项。用 waitFor(condition, {timeoutMs})。"
            position = len(value) if rule == "minItems" else expected
            if rule == "maxItems":
                return (
                    (*path, position),
                    f"多余的位置参数。该方法最多接受 {expected} 个参数。",
                )
            item = error.schema["prefixItems"][position]
            if item == _SIGNATURES["up"]["prefixItems"][0]:
                return ("args", 0), "请单独传 {key} 或 {button}。"
            if item == _SIGNATURES["move"]["prefixItems"][0]:
                return ("args", 0), "请传控件、坐标或相对位移 {by:[dx,dy]}。"
            if item == _DELTA:
                return ("args", 1), "请传滚动增量 {x,y}，至少有一项为非零整数。"
            shape = item.get("$ref", "").split("/")[-1] or item.get("type", "")
            return (
                (*path, position),
                f"缺少第 {position + 1} 个参数，需要 {shape}。",
            )
        return path, "请传恰好两个坐标 [x,y]。"
    if rule == "anyOf":
        if "properties" in error.schema:
            if method == "scroll" and path == ("args", 1):
                return path, "滚动增量 x、y 至少有一项为非零整数。"
            return (
                path,
                "请提供有效定位条件，例如 {role} 或 {contains}。within 仅限定范围。",
            )
        if error.schema == _DEFS["AppSelector"]:
            return (
                path,
                "应用选择器请用全名、一个应用条件 {path}、{appId}、{platformId}、{instanceId} 或完整应用 target。",
            )
        if error.schema == _DEFS["Selector"]:
            return (
                path,
                "选窗用 select({windowId})、select(part.value.target) 或 select({app,window})。",
            )
        if error.schema == _DEFS["Condition"]:
            return (
                path,
                "只传一种等待条件，使用 element、window、foreground 或 changed 与 field、since。",
            )
        if error.schema == _DEFS["WritableValue"]:
            return path, "请传标量、{x,y}、{width,height} 或 {location,length}。"
        if path[-1] == "screenshot":
            return path, "请传布尔值或截图选项 {crop,maxWidth,maxHeight}。"
        if error.schema == _DEFS["Point"]:
            return (
                path,
                "请用截图像素 [x,y]、{pixel:[x,y],observationId} 或整窗千分坐标 {normalized:[x,y]}。",
            )
        if error.schema in (_DEFS["Hit"], _SIGNATURES["move"]["prefixItems"][0]):
            relative = " 相对移动可用 {by:[dx,dy]}。" if method == "move" else ""
            return (
                path,
                "单独传控件序号、{observationId,index}、定位条件或坐标 [x,y]，勿混用。"
                + relative,
            )
        if error.schema in (_SIGNATURES["down"], _SIGNATURES["up"]["prefixItems"][0]):
            return ("args", 0), "请单独传 {key} 或 {button}。"
        return path, "请用正整数序号、{observationId,index} 或定位条件，勿混用。"
    if rule == "not":
        if path[-1] == "screenshot":
            return path, "tree:false 时请启用截图或保留控件树。"
        if "root" in expected.get("required", []):
            return (*path, "screenshot", "crop"), "root 和截图 crop 只能指定一个。"
        if "name" in expected.get("required", []):
            return path, "name 和 contains 只能指定一个。"
        return path, "请传单个按键，不含空白和组合键分隔符。"
    if "maxLength" in error.schema:
        source = {
            "windowId": "windows() 的窗口 target",
            "foreground": "windows() 的窗口 target",
            "instanceId": "应用或窗口 target",
            "appId": "apps() 的安装项",
        }.get(path[-1], "原观察的 meta.observationId")
        return path, f"ID 种类或格式不符。请从{source}原样复制完整 ID。"
    if rule == "pattern":
        return path, "请使用桌面宿主上的绝对路径。" if path[
            -1
        ] == "path" else "请输入非空白字符串。"
    if rule == "enum" and isinstance(value, str):
        if hint := suggest_name(value, [k for k in expected if isinstance(k, str)]):
            return path, f"请检查大小写和拼写，是否要用 {hint}。"
    if rule == "enum" and path[-1] == "role":
        return path, "请使用标准 role，原生角色名请用 nativeRole。"
    if rule == "const" and method == "click" and path[-1] == "button":
        return path, '双击仅支持 "left"。其他按键请用单击。'
    if rule in {"const", "enum"}:
        values = expected if rule == "enum" else [expected]
        return path, "请使用 " + "、".join(json.dumps(v) for v in values) + "。"
    if rule == "type":
        types = expected if isinstance(expected, list) else [expected]
        return path, "需要 " + " 或 ".join(types) + " 类型。"
    if rule == "uniqueItems":
        return path, "请移除重复项。"
    if rule == "minProperties":
        return path, "请至少指定一个状态，例如 {enabled:true}。"
    if rule == "minLength":
        return path, "请提供非空字符串。"
    if rule == "minimum" and expected == 1 and error.schema == _POSITIVE:
        return path, "请使用从 1 开始的正整数。"
    operator = {"minimum": ">=", "maximum": "<=", "exclusiveMinimum": ">"}.get(rule)
    if operator:
        return path, f"数值须 {operator} {expected}。"
    return path, f"请核对参数约束 {rule}。"


def validate_call(arguments: dict) -> tuple[str, list]:
    """Validate without coercion, inserting defaults or acquiring desktop state."""
    # Loading the script catalog can itself initialize the Code Mode package.
    from pulsara_agent.code_mode.contracts import CodeModeError
    from pulsara_agent.code_mode.json_values import check_json

    try:
        check_json(arguments, computer=True)
    except (CodeModeError, RecursionError) as exc:
        raise ValidationError(f"Invalid computer JSON arguments: {exc}") from exc

    if not isinstance(arguments, dict):
        raise ValidationError("computer 需要包含 method 和 args 的对象。")
    error = next(_VALIDATOR.iter_errors(arguments), None)
    if error is not None:
        path, detail = _diagnostic(error, arguments)
        method = arguments.get("method")
        name = f"computer.{method}" if method in COMPUTER_METHODS else "computer"
        raise ValidationError(f"{name} {detail}", path=path)

    method, args = arguments["method"], arguments["args"]
    if method == "select" and len(args) == 2 and isinstance(args[0], dict):
        target, options = args
        if _app_scope(target) and options.get("screenshot", False) is not False:
            raise ValidationError(
                "computer.select " + _WINDOW_CAPTURE_HINT,
                path=("args", 1, "screenshot"),
            )
    if method == "waitFor" and "changed" in args[0]:
        locator, field = args[0]["changed"], args[0]["field"]
        key = "contains" if field == "name" and "contains" in locator else field
        if key in locator or field in locator.get("state", {}):
            conflict = ("state", field) if field in _FLAGS else (key,)
            raise ValidationError(
                f"computer.waitFor 正在等待 {field} 变化，请用其他稳定属性定位。",
                path=("args", 0, "changed", *conflict),
            )
    if method == "pressKey":
        # Each modifier may occur only once (§6.2). Reject impossible chords
        # before allocating a substring for every delimiter.
        if args[0].count("+") > len(_MODIFIERS):
            raise ValidationError(
                "computer.pressKey 修饰键不能重复，最后保留一个按键，例如 primary+shift+s。",
                path=("args", 0),
            )
        *prefix, key = args[0].split("+")
        if (
            not key
            or any(char.isspace() for char in args[0])
            or (prefix and key.isascii() and key.lower() in _MODIFIERS)
        ):
            raise ValidationError(
                "computer.pressKey 末尾需要一个主键，用 + 连接且不含空格。例如 primary+shift+s，加号键用 Plus。",
                path=("args", 0),
            )
        if any(not part.isascii() or part.lower() not in _MODIFIERS for part in prefix):
            raise ValidationError(
                "computer.pressKey 主键前只能使用修饰键，可用修饰键为 "
                + "、".join(_MODIFIERS)
                + "。",
                path=("args", 0),
            )
        if len(set(map(str.lower, prefix))) != len(prefix):
            raise ValidationError(
                "computer.pressKey 修饰键不能重复，大小写视为同一个键。",
                path=("args", 0),
            )
    return method, args
