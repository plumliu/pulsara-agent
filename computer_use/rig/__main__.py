"""Exercise production macOS RPC and verify outcomes over the fixture's own pipe."""

import argparse
import asyncio
import base64
from io import BytesIO
import json
from pathlib import Path
from time import monotonic
import traceback

from PIL import Image

from computer_use.rig import Rig, fixture_host
from pulsara_agent.identity import random_id


def one(rows):
    (row,) = rows
    return row


class Driver:
    def __init__(self, rig: Rig, evidence: dict):
        self.rig = rig
        self.log = evidence["calls"] = []
        self.states = evidence["readback"] = []
        self.session = random_id("session")
        self.cell = random_id("cell")
        self.instance_id = random_id("desktop-instance")
        self.instance = None
        self.scope = {}

    async def call(
        self, method, *, error=None, error_dispatch="none", cancel=None, **data
    ):
        request = dict(
            session_id=self.session,
            cell_id=self.cell,
            call_id=random_id("call"),
            method=method,
            data=data,
        )
        entry = {"request": request}
        self.log.append(entry)
        response = await self.rig.computer_host.request(**request, cancel=cancel)
        entry["response"] = response
        if error:
            assert response["ok"] is False and response["error"]["code"] == error, (
                response
            )
            assert (
                response.get("effect", {}).get("dispatch", "none") == error_dispatch
            ), response
        else:
            assert response["ok"] is True, response
        return response

    async def action(self, method, **data):
        result = await self.call(method, **self.scope, **data)
        assert result["effect"]["dispatch"] == "sent", result
        return result

    async def state(self, op="state", *, card="A", until=None):
        # Test observation deadline for AppKit's event queue and delayed Apply.
        # Never retry an action. Preserve the final read even on timeout.
        start = monotonic()
        state = await self.rig.state(op, card=card)
        while until and not until(state) and monotonic() - start < 2:
            await asyncio.sleep(0.025)
            state = await self.rig.state()
        self.states.append(state)
        assert not state.get("error"), state
        assert not until or until(state), "Expected change absent in fixture readback"
        return state

    async def discover(self):
        state = await self.state()
        result = await self.call("status", keys=True)
        assert result["connected"] and result["platform"] == "macos", result
        assert result["control"] == "agent" and result["locked"] is False, result
        assert "shift" in result["modifiers"] and "ArrowLeft" in result["keys"], result
        catalog = await self.call("apps", query="Pulsara Fixture")
        assert catalog["complete"], catalog
        app = one(catalog["apps"])
        assert app["app"]["platformId"] == "dev.pulsara.fixture"
        self.instance = one(app["instances"])
        assert self.instance["pid"] == state["pid"]

    async def windows(self):
        result = await self.call(
            "windows", instance=self.instance, observationId=random_id("observation")
        )
        assert result["complete"], result
        return result["windows"]

    def select(self, row):
        self.scope = {
            "instance": self.instance,
            "window": row["ref"],
            "target": {
                "kind": "DESKTOP_WINDOW",
                "windowId": random_id("desktop-window"),
                "instanceId": self.instance_id,
            },
        }

    async def observe(self, **options):
        observation = random_id("observation")
        result = await self.call(
            "observe",
            **self.scope,
            observationId=observation,
            options={"tree": True, "screenshot": False, "details": True, **options},
        )
        return observation, result


def ref(observation, tree, identifier):
    node = one(n for n in tree["nodes"] if n.get("identifier") == identifier)
    return {"observationId": observation, "index": node["index"]}


def normalized(observation, window, point):
    return {
        "observationId": observation,
        "normalized": [
            round(1000 * v / extent)
            for v, extent in zip(window[point], window["size"], strict=True)
        ],
    }


async def inspect(d):
    initial_id, initial = await d.observe(details=False)
    assert initial["complete"], initial["issues"]
    assert any(
        n["role"] == "textField" and n["name"] == "Title" for n in initial["nodes"]
    )
    assert any(n["role"] == "menuBar" for n in initial["nodes"])
    assert not any(n["role"] == "menu" for n in initial["nodes"])
    await d.call("forget", observationIds=[initial_id])
    observation, tree = await d.observe()
    assert tree["complete"], tree["issues"]
    for identifier, role, name, action in (
        ("entry", "textField", "Title", "AXTextField.AXValue.Set"),
        ("notes", "textArea", "Notes", "AXTextArea.AXValue.Set"),
        ("apply", "button", "Apply", "AXPress"),
    ):
        row = one(n for n in tree["nodes"] if n.get("identifier") == identifier)
        assert (row["role"], row["name"]) == (role, name)
        assert action in row["actions"]
        if identifier != "apply":
            assert row["state"]["editable"] is True
    title = ref(observation, tree, "entry")
    actions = await d.call("actions", **d.scope, element=title)
    assert "AXTextField.AXValue.Set" in actions["actions"], actions
    schema = await d.call("actionSchema", name="AXTextField.AXValue.Set")
    assert "argument" in schema["parameters"]["properties"]
    for limit in ({"maxElements": 1}, {"maxDepth": 0}):
        _, partial = await d.observe(**limit)
        assert (
            len(partial["nodes"]) == 1
            and partial["complete"] is False
            and partial["issues"]
        )
    await d.call("forget", observationIds=[observation])
    await d.call("actions", **d.scope, element=title, error="stale_observation")
    state = await d.state()
    assert not state["was_active"] and one(state["windows"])["entry"] == ""


async def secure(d):
    observation, tree = await d.observe()
    row = one(node for node in tree["nodes"] if node["state"].get("secure"))
    assert row["role"] == "textField" and row["name"] is None
    assert "FixtureOnly42" not in json.dumps(tree)
    assert not {
        "value",
        "identifier",
        "description",
        "selection",
        "selectedText",
        "placeholder",
        "actions",
    }.intersection(row)
    element = {"observationId": observation, "index": row["index"]}
    await d.call("actions", **d.scope, element=element, error="secure_input")
    await d.call(
        "setValue", **d.scope, element=element, value="Blocked", error="secure_input"
    )
    assert not one((await d.state())["windows"])["secure_changed"]


async def edit(d):
    observation, tree = await d.observe()
    entry = ref(observation, tree, "entry")
    edit = await d.action("setValue", element=entry, value="春季计划🌙")
    assert edit["effect"]["valueMatches"] is True
    assert one((await d.state())["windows"])["entry"] == "春季计划🌙"
    await d.action("invoke", element=ref(observation, tree, "apply"))
    state = await d.state(
        until=lambda s: one(s["windows"])["result"] == "Applied 1 · 春季计划🌙"
    )
    assert one(state["windows"])["applies"] == 1
    await d.call(
        "invoke",
        **d.scope,
        element=ref(observation, tree, "publish"),
        error="not_actionable",
    )
    await d.call(
        "setValue",
        **d.scope,
        element=ref(observation, tree, "result"),
        value="Locked",
        error="not_actionable",
    )
    await d.action(
        "perform", element=entry, name="AXTextField.AXValue.Set", argument="Revision"
    )
    state = one((await d.state())["windows"])
    assert (state["entry"], state["applies"], state["result"]) == (
        "Revision",
        1,
        "Applied 1 · 春季计划🌙",
    )
    priority = ref(observation, tree, "priority")
    await d.action("setValue", element=priority, value=8)
    await d.call(
        "setValue", **d.scope, element=priority, value=11, error="out_of_bounds"
    )
    pinned = ref(observation, tree, "pinned")
    # AppKit's checkbox offers AXPress only. A boolean setter must not toggle it.
    await d.call(
        "setValue", **d.scope, element=pinned, value=True, error="not_actionable"
    )
    state = one((await d.state())["windows"])
    assert state["priority"] == 8 and state["pinned"] is False
    await d.action("invoke", element=pinned)
    await d.state(until=lambda s: one(s["windows"])["pinned"] is True)


async def selection(d):
    notes = ref(*(await d.observe()), "notes")
    await d.call(
        "selectText",
        **d.scope,
        element=notes,
        text="晨会",
        options={},
        error="ambiguous",
    )
    for text, options, start, length in [
        ("晨会", {"prefix": "，"}, 5, 2),
        ("🌙", {}, 2, 2),
        ("🌙", {"mode": "after"}, 4, 0),
        ("晨会", {"suffix": "☀️", "mode": "before"}, 5, 0),
    ]:
        await d.action("selectText", element=notes, text=text, options=options)
        actual = one((await d.state())["windows"])
        assert actual["notes"] == "晨会🌙，晨会☀️"
        assert actual["selection"] == {
            "location": start,
            "length": length,
            "text": text if length else "",
        }
    await d.action("setValue", element=notes, value="Changed")
    await d.call(
        "selectText", **d.scope, element=notes, text="🌙", error="stale_observation"
    )
    assert one((await d.state())["windows"])["notes"] == "Changed"


async def windows(d):
    rows = await d.windows()
    assert len(rows) == 2 and all(r["title"] == "Draft" for r in rows)
    assert rows[0]["ref"] != rows[1]["ref"]
    bindings = {}
    outside_focus = []
    for row in rows:
        d.select(row)
        observation, tree = await d.observe()
        # Both ordinary sibling windows must survive the native observation.
        # The runtime compares their identities across samples, never titles.
        assert all(
            any(candidate["ref"] == known["ref"] for candidate in tree["windows"])
            for known in rows
        )
        card = one(n for n in tree["nodes"] if n.get("identifier") == "card")["value"]
        bindings[card] = d.scope, ref(observation, tree, "entry")
        if tree["focusedWindow"] != row["ref"]:
            outside_focus.append(d.scope)
    assert bindings.keys() == {"Card A", "Card B"}
    # Direct keyboard input still has an exact window precondition. It
    # cannot drift into the application's other focused window.
    d.scope = one(outside_focus)
    rejected = await d.call(
        "typeText",
        **d.scope,
        text="wrong window",
        options={},
        error="wrong_focus",
        observationId=random_id("observation"),
    )
    receiver = one(row for row in rows if row["ref"] != d.scope["window"])
    assert rejected["receiverWindow"]["ref"] == receiver["ref"]
    state = await d.state()
    assert all(w["entry"] == "" for w in state["windows"]) and not state["events"]
    d.scope, entry = bindings["Card B"]
    await d.action("setValue", element=entry, value="B only")
    state = await d.state()
    assert {w["card"]: w["entry"] for w in state["windows"]} == {"A": "", "B": "B only"}
    await d.state("sheet", card="B")
    sample, parent = await d.observe()
    dialog = one(row for row in parent["windows"] if row["modal"])
    sheet = one(row for row in await d.windows() if row["modal"])
    assert sheet["parent"] == d.scope["window"] and dialog["ref"] == sheet["ref"]
    bounds = one(row for row in parent["windows"] if row["ref"] == sheet["parent"])[
        "bounds"
    ]
    frame = sheet["bounds"]
    center = [
        round(1000 * (frame[axis] + frame[extent] / 2 - bounds[axis]) / bounds[extent])
        for axis, extent in (("x", "width"), ("y", "height"))
    ]
    hit = await d.call(
        "elementAt",
        **d.scope,
        observationId=random_id("observation"),
        point={"observationId": sample, "normalized": center},
    )
    assert not hit["complete"] and hit["node"] is None
    assert hit["receiverWindow"]["ref"] == sheet["ref"]
    blocked = await d.call(
        "click",
        **d.scope,
        observationId=random_id("observation"),
        at={"observationId": sample, "normalized": center},
        options={},
        error="obstructed",
    )
    assert blocked["receiverWindow"]["ref"] == sheet["ref"]
    assert blocked["effect"]["dispatch"] == "none"
    await d.state("dismiss", card="B")
    _, parent = await d.observe()
    assert all(row["ref"] != sheet["ref"] for row in parent["windows"])
    await d.state("replace", card="B")
    await d.call(
        "setValue",
        **d.scope,
        element=entry,
        value="Must not arrive",
        error="stale_target",
    )
    assert all(w["entry"] == "" for w in (await d.state())["windows"])
    d.scope, _ = bindings["Card A"]
    state = await d.state("stack", card="B")
    observation, _ = await d.observe()
    await d.call(
        "click",
        **d.scope,
        at=normalized(observation, state["windows"][0], "dot"),
        error="target_required",
    )
    assert not any(w["painted_hits"] for w in (await d.state())["windows"])


async def click_dot(d, window):
    x, y = window["dot"]
    crop = {"x": x - 40, "y": y - 40, "width": 80, "height": 80}
    observation, result = await d.observe(
        tree=False, screenshot={"crop": crop, "maxWidth": 40}
    )
    frame = result["frame"]
    assert frame["region"] == crop and frame["width"] == frame["height"] == 40
    with Image.open(
        BytesIO(base64.b64decode(result["pngBase64"], validate=True))
    ) as image:
        assert image.format == "PNG" and image.size == (40, 40)
        r, g, b = image.convert("RGB").getpixel((20, 20))
        assert b > r > g, (r, g, b)
    pixel = {"pixel": [20, 20], "observationId": observation}
    await d.call(
        "click", **d.scope, at={**pixel, "pixel": [40, 20]}, error="out_of_bounds"
    )
    await d.action("click", at=pixel, options={"route": "direct"})
    state = await d.state(until=lambda s: s["windows"][0]["painted_hits"] == 1)
    for kind in ["leftMouseDown", "leftMouseUp"]:
        event = one(e for e in state["events"] if e["type"] == kind)
        assert event["window"] == window["window"]
        assert all(
            abs(actual - expected) <= 1
            for actual, expected in zip(event["location"], (x + 1, y + 1), strict=True)
        )
    return pixel


async def capture(d):
    window = one((await d.state())["windows"])
    pixel = await click_dot(d, window)
    await d.state("move")
    await d.call("click", **d.scope, at=pixel, error="stale_observation")
    assert one((await d.state())["windows"])["painted_hits"] == 1


async def gesture(d):
    window = one((await d.state())["windows"])
    motion = await d.action("move", to={"by": [12, -6]}, options={"route": "direct"})
    assert motion["effect"]["systemMotionRequested"] is False
    await d.state(
        until=lambda s: any(
            e.get("delta") == [12, -6] and e["window"] == window["window"]
            for e in s["events"]
            if e["type"] == "mouseMoved"
        )
    )
    await drag_scroll(d, window)


async def drag_scroll(d, window):
    observation, _ = await d.observe()
    start = normalized(observation, window, "dot")
    end = normalized(observation, window, "drop")
    await d.action("drag", **{"from": start, "to": end}, options={"durationMs": 250})
    state = await d.state(until=lambda s: s["windows"][0]["drops"] == 1)
    events = [e for e in state["events"] if e["type"].startswith("leftMouse")]
    assert all(e["window"] == window["window"] for e in events)
    assert events[0]["type"] == "leftMouseDown" and events[-1]["type"] == "leftMouseUp"
    assert any(e["type"] == "leftMouseDragged" for e in events)
    await d.action(
        "scroll", at=normalized(observation, window, "scroller"), delta={"x": 2, "y": 3}
    )
    await d.state(until=lambda s: all(v > 0 for v in s["windows"][0]["scroll"]))


async def exercise_covered(d):
    state = await d.state(until=lambda s: s["windows"][0]["occluded"])
    if len(state["windows"]) == 2:
        assert state["coversA"]
    target = state["windows"][0]
    pixel = await click_dot(d, target)
    await drag_scroll(d, target)
    observation, tree = await d.observe()
    hit = await d.call(
        "elementAt",
        **d.scope,
        observationId=random_id("observation"),
        point=normalized(observation, target, "titleField"),
    )
    assert (
        hit["complete"]
        and hit["node"]["role"] == "textField"
        and hit["node"]["name"] == "Title"
    )
    await d.action("click", at=ref(observation, tree, "pinned"))
    state = await d.state(until=lambda s: s["windows"][0]["pinned"])
    assert state["windows"][0]["occluded"] and not state["was_active"]
    if len(state["windows"]) == 2:
        assert state["coversA"]
        cover = state["windows"][1]
        assert not cover["pinned"] and not cover["painted_hits"] and not cover["drops"]
        assert cover["scroll"] == [0, 0]
    if "pinCenter" in target:
        await d.call(
            "click",
            **d.scope,
            at=normalized(observation, target, "pinCenter"),
            error="secure_input",
        )
        assert not (await d.state())["windows"][0]["secure_changed"]
    assert all(
        e["window"] == target["window"]
        for e in state["events"]
        if e["type"] != "mouseMoved"
    )
    for call in d.log:
        effect = call["response"].get("effect", {})
        if effect.get("dispatch") == "sent":
            assert effect["via"] == "direct" and effect["deliveredTo"] == "window"
            assert effect["systemMotionRequested"] is False
    return pixel


async def covered(d):
    async with fixture_host() as other:
        cover = await other.state("cover")
        d.states.append(cover)
        await exercise_covered(d)
        target = await d.state()
        after = await other.state()
        d.states.append(after)
        assert after["pid"] == cover["pid"] != target["pid"]
        front, back = one(after["windows"]), one(target["windows"])
        assert back["occluded"] and not front["occluded"]
        for axis in (0, 1):
            offset = back["origin"][axis] - front["origin"][axis]
            assert 0 <= offset <= front["size"][axis] - back["size"][axis]
        assert not any(e["type"] != "mouseMoved" for e in after["events"])


async def sibling(d):
    await d.state("cover", card="B")
    pixel = await exercise_covered(d)
    await d.state("move")
    await d.call("click", **d.scope, at=pixel, error="stale_observation")


async def stacked(d):
    await d.state("stack", card="B")
    await exercise_covered(d)


async def keyboard(d):
    observation, tree = await d.observe()
    entry = ref(observation, tree, "entry")
    notes = ref(observation, tree, "notes")
    await d.call(
        "typeText",
        **d.scope,
        text="wrong",
        options={"expectFocus": notes},
        error="wrong_focus",
    )
    state = await d.state()
    assert not state["events"] and one(state["windows"])["entry"] == ""
    options = {"route": "direct", "expectFocus": entry}
    result = await d.action("typeText", text="春🌙a", options=options)
    assert result["effect"]["deliveredTo"] == "app"
    await d.state(until=lambda s: one(s["windows"])["entry"] == "春🌙a")
    await d.action("pressKey", chord="shift+ArrowLeft", options=options)
    state = await d.state(
        until=lambda s: (
            one(s["windows"])["entry_selection"]["text"] == "a"
            and s["events"][-1]["type"] == "flagsChanged"
            and s["events"][-1]["flags"] == 0
        )
    )
    observation, tree = await d.observe()
    entry = ref(observation, tree, "entry")
    options["expectFocus"] = entry
    await d.action("selectText", element=entry, text="春", options={"mode": "before"})
    state = await d.state(
        until=lambda s: one(s["windows"])["entry_selection"]["location"] == 0
    )
    start = len(state["events"])
    key = {"key": "ArrowRight"}
    result = await d.action("down", input=key, options=options)
    held = one(result["held"])
    assert (
        held["key"] == key["key"]
        and held["route"] == "direct"
        and not held["uncertain"]
    )
    await d.state(until=lambda s: one(s["windows"])["entry_selection"]["location"] == 1)
    d.cell = random_id("cell")
    repeated = await d.action("down", input=key, options={**options, "repeat": True})
    assert repeated["held"] == [held]
    # The second right movement advances once over 🌙, two UTF-16 code units.
    await d.state(until=lambda s: one(s["windows"])["entry_selection"]["location"] == 3)
    assert (await d.call("releaseAll", onlyCell=True))["held"] == [held]
    released = await d.call("up", input=key)
    assert not released["held"] and released["effect"]["released"] == [held]
    state = await d.state(
        until=lambda s: any(e["type"] == "keyUp" for e in s["events"][start:])
    )
    events = state["events"][start:]
    assert [(e["type"], e["repeat"]) for e in events] == [
        ("keyDown", False),
        ("keyDown", False),
        ("keyUp", False),
    ]
    assert len({e["keyCode"] for e in events}) == 1
    assert all(e["window"] == one(state["windows"])["window"] for e in events)
    assert (await d.call("releaseAll"))["effect"]["dispatch"] == "none"


async def fixture_scope(d):
    await d.call(
        "windows",
        instance={**d.instance, "startSeconds": d.instance["startSeconds"] + 1},
        observationId=random_id("observation"),
        error="unsupported",
    )
    assert one(d.rig.events) == {
        "kind": "blocked",
        "sessionId": d.session,
        "method": "windows",
    }
    _, tree = await d.observe()
    assert tree["complete"] and tree["nodes"]
    assert not (await d.state())["events"]


async def cancellation(d):
    # Wait for real AppKit delivery, then interrupt the long press. Never
    # assume that cancellation implies the original event wasn't dispatched.
    stop = asyncio.Event()
    press = asyncio.create_task(
        d.call(
            "pressKey",
            **d.scope,
            chord="ArrowLeft",
            options={"holdMs": 5000},
            cancel=stop,
            error="cancelled",
            error_dispatch="partial",
        )
    )
    try:
        await d.state(until=lambda s: any(e["type"] == "keyDown" for e in s["events"]))
    finally:
        stop.set()
        result = await press
    assert not result["held"]
    state = await d.state(
        until=lambda s: any(e["type"] == "keyUp" for e in s["events"])
    )
    assert [e["type"] for e in state["events"]] == ["keyDown", "keyUp"]
    assert state["events"][0]["keyCode"] == state["events"][1]["keyCode"]
    assert (await d.call("releaseAll"))["effect"]["dispatch"] == "none"


async def contention(d):
    other = Driver(d.rig, {})
    other.log, other.states = d.log, d.states
    other.instance = d.instance
    other.select(one(await other.windows()))
    key = {"key": "ArrowRight"}
    try:
        held = one((await d.action("down", input=key, options={}))["held"])
        await d.state(until=lambda s: any(e["type"] == "keyDown" for e in s["events"]))
        noop = await other.call("up", input=key)
        assert noop["effect"]["dispatch"] == "none"
        assert not noop["effect"]["released"] and not noop["held"]
        await other.call(
            "pressKey",
            **other.scope,
            chord="ArrowLeft",
            options={},
            error="input_conflict",
        )
        assert not (await other.call("releaseAll"))["held"]
        assert (await d.call("status"))["held"] == [held]
        assert [e["type"] for e in (await d.state())["events"]] == ["keyDown"]
        released = await d.call("closeSession")
        assert released["effect"]["released"] == [held] and not released["held"]
        await d.state(until=lambda s: any(e["type"] == "keyUp" for e in s["events"]))
        await other.action("pressKey", chord="ArrowLeft", options={})
        state = await d.state(until=lambda s: len(s["events"]) >= 4)
        down, up, second, done = state["events"]
        assert [e["type"] for e in state["events"]] == ["keyDown", "keyUp"] * 2
        assert down["keyCode"] == up["keyCode"] != second["keyCode"] == done["keyCode"]
    finally:
        await other.call("closeSession")


async def held_handoff(d):
    held = one(
        (await d.action("down", input={"key": "ArrowRight"}, options={}))["held"]
    )
    await d.state(until=lambda s: any(e["type"] == "keyDown" for e in s["events"]))
    release = await d.call("handoff", reason="Fixture handoff with held input")
    assert release["effect"]["released"] == [held] and not release["held"]
    assert (await d.call("status"))["control"] == "user"
    state = await d.state(
        until=lambda s: any(e["type"] == "keyUp" for e in s["events"])
    )
    assert [e["type"] for e in state["events"]] == ["keyDown", "keyUp"]
    assert state["events"][0]["keyCode"] == state["events"][1]["keyCode"]


async def first_mouse(d):
    window = one((await d.state())["windows"])
    observation, _ = await d.observe()
    await d.action("click", at=normalized(observation, window, "dot"), options={})
    state = await d.state(until=lambda s: one(s["windows"])["first_mouse_checks"] > 0)
    assert not state["was_active"]
    assert one(state["windows"])["painted_hits"] == 0
    assert len([e for e in state["events"] if e["type"] == "leftMouseDown"]) <= 1


async def handoff(d):
    stops = []
    unsubscribe = d.rig.computer_host.subscribe_stop(
        lambda session, reason: stops.append((session, reason))
    )
    try:
        reply = await d.call("handoff", reason="Fixture handoff test")
        assert reply["held"] == [] and reply["effect"]["dispatch"] == "sent"
        assert one(stops)[0] == d.session
        assert (await d.call("status"))["control"] == "user"
        await d.call(
            "windows",
            instance=d.instance,
            observationId=random_id("observation"),
            error="interference",
        )
        d.rig.computer_host.human_turn_started(d.session)
        d.cell = random_id("cell")
        assert (await d.call("status"))["control"] == "agent"
        assert one(await d.windows())["title"] == "Draft"
        assert not (await d.state())["events"]
    finally:
        unsubscribe()


async def lifecycle(d):
    window = one((await d.state())["windows"])
    await d.state("minimize", until=lambda s: one(s["windows"])["minimized"])
    assert one(await d.windows())["minimized"] is True
    shown = await d.action("show", observationId=random_id("observation"))
    state = await d.state(until=lambda s: not one(s["windows"])["minimized"])
    assert one(state["windows"])["window"] == window["window"]
    assert shown["window"]["ref"] == d.scope["window"]
    activated = await d.call("activate", **d.scope)
    assert activated["effect"]["dispatch"] in {"none", "sent"}
    await d.state(until=lambda s: s["active"])
    assert one(await d.windows())["foreground"] is True
    try:
        launched = await d.call("launch", app=d.instance["app"])
        assert launched["effect"]["dispatch"] == "sent"
        new = one(launched["instances"])
        assert new["app"] == d.instance["app"]
        if new["pid"] == d.instance["pid"]:
            assert launched["outcome"] == "reused"
        else:
            assert launched["outcome"] in {"started", "pending"}
            await d.state(until=lambda s: s["peer_pids"] == [new["pid"]])
    finally:
        await d.state("quitPeers", until=lambda s: not s["peer_pids"])


async def system_input(d):
    await d.call("activate", **d.scope)
    await d.state(until=lambda s: s["active"] and one(s["windows"])["key"])
    assert one(await d.windows())["foreground"] is True
    observation, tree = await d.observe()
    entry = ref(observation, tree, "entry")
    await d.action("typeText", text="ab", options={"expectFocus": entry})
    await d.state(until=lambda s: one(s["windows"])["entry_selection"]["location"] == 2)
    result = await d.action(
        "pressKey", chord="ArrowLeft", options={"route": "system", "expectFocus": entry}
    )
    assert result["effect"]["via"] == "system"
    state = await d.state(
        until=lambda s: one(s["windows"])["entry_selection"]["location"] == 1
    )
    window = one(state["windows"])
    point = normalized(observation, window, "dot")
    before_move = len(state["events"])
    result = await d.action("move", to=point, options={"route": "system"})
    assert result["effect"]["systemMotionRequested"] is True
    state = await d.state(
        until=lambda s: any(
            e["type"] == "mouseMoved"
            and e["window"] == window["window"]
            and all(
                abs(a - b) <= 1
                for a, b in zip(e["location"], window["dot"], strict=True)
            )
            for e in s["events"][before_move:]
        )
    )
    assert state["active"]
    button = {"button": "left"}
    held = one(
        (await d.action("down", input=button, options={"route": "direct"}))["held"]
    )
    d.cell = random_id("cell")
    assert (await d.call("up", input=button))["effect"]["released"] == [held]
    await d.state(until=lambda s: one(s["windows"])["painted_hits"] == 1)


CASES = {
    f.__name__: f
    for f in (
        inspect,
        secure,
        edit,
        selection,
        windows,
        capture,
        gesture,
        covered,
        sibling,
        stacked,
        keyboard,
        cancellation,
        contention,
        held_handoff,
        first_mouse,
        fixture_scope,
        handoff,
    )
}


EXPLICIT = {"lifecycle": lifecycle, "system_input": system_input}


async def run(name, report):
    async with fixture_host(
        windows={"windows": "same", "sibling": "different", "stacked": "different"}.get(
            name, "single"
        ),
        visible=name in ("capture", "gesture", "first_mouse", "system_input"),
        reject_first_mouse=name == "first_mouse",
        secure=name in ("secure", "sibling"),
        lifecycle=name == "lifecycle",
        system_probe=name == "system_input",
        native_probes=True,
    ) as rig:
        report["rig_events"] = rig.events
        d = Driver(rig, report)
        try:
            await d.discover()
            if name != "windows":
                rows = await d.windows()
                if name in ("sibling", "stacked"):
                    assert len(rows) == 2
                    rows = [w for w in rows if w["title"] == "Draft"]
                row = one(rows)
                assert row["title"] == "Draft" and row["unit"] == "point"
                d.select(row)
            await (EXPLICIT | CASES)[name](d)
        finally:
            closed = await d.call("closeSession")
            assert not closed["held"]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[*CASES, *EXPLICIT], action="append")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.touch(mode=0o600, exist_ok=False)
    results = []
    for name in args.case or CASES:
        start = monotonic()
        report = {"case": name}
        results.append(report)
        try:
            await run(name, report)
        except Exception:
            report["failure"] = traceback.format_exc()
        report["elapsedSeconds"] = monotonic() - start
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2))
        print(name, "FAILED" if "failure" in report else "passed", flush=True)
    return int(any("failure" in r for r in results))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
