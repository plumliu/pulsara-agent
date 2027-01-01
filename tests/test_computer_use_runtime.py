"""Session semantics above the device. Real Cell/PG coverage is in test_computer_use_kernel."""

from __future__ import annotations

import asyncio
import base64
from collections import Counter
from io import BytesIO
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from pulsara_agent.computer_use.context import ComputerInput
from pulsara_agent.computer_use.evidence import VisibleObservation
from pulsara_agent.computer_use.runtime import ComputerRuntime
from pulsara_agent.conversation_kernel.image_validation import HostPromptImageValidator
from pulsara_agent.identity import random_id


class Desktop:
    """Two real identities with the same title and independently changing controls."""

    def __init__(self):
        self.app = {
            "name": "Editor",
            "path": "/Editor.app",
            "platformId": "test.editor",
        }
        self.instance = {"app": self.app, "pid": 101, "startSeconds": 30}
        self.windows = []
        self.calls = []
        self.complete = True
        self.control = "agent"
        self.locked = False
        self.value = "A"
        self.replaced = False
        self.observed = asyncio.Event()
        self.block_observe = False
        self.pending_release = {}
        self.effect = {
            "via": "direct",
            "dispatch": "sent",
            "foregroundChanged": None,
            "pointerMoved": False,
        }
        self.stop = None
        self.idle = []
        self.runtime = ComputerRuntime(session_id=random_id("session"), host=self)

    def desktop_idle(self, session_id):
        self.idle.append(session_id)

    def human_turn_started(self, session_id):
        assert session_id == self.runtime.session_id
        self.control = "agent"

    def subscribe_stop(self, callback):
        self.stop = callback
        return lambda: setattr(self, "stop", None)

    def cell(self, *, visible=None, frozen=None):
        cell_id = random_id("cell")
        selected = self.runtime.selection
        if visible:
            selected = visible.selection
            proof = VisibleObservation(
                selected.evidence, visible.current, visible.tree, visible.image
            )
        else:
            proof = None
        captured = frozen or ComputerInput(selected, proof)
        self.runtime.cell_started(
            cell_id, SimpleNamespace(computer_input=captured), asyncio.Event()
        )
        return self.runtime._cells[cell_id]

    async def request(
        self, *, session_id, cell_id, call_id, method, data, cancel=None, budget=None
    ):
        assert session_id == self.runtime.session_id
        self.calls.append((method, data))
        if method == "status":
            return {
                "ok": True,
                "platform": "macos",
                "connected": True,
                "locked": self.locked,
                "accessibility": True,
                "capture": True,
                "control": self.control,
                "held": list(self.pending_release.values()),
            }
        if self.control == "user" and method not in (
            "up",
            "releaseAll",
            "forget",
            "closeSession",
        ):
            return {
                "ok": False,
                "error": {"code": "interference", "message": "Paused"},
                "interference": ["user"],
            }
        if method == "apps":
            return {
                "ok": True,
                "apps": [{"app": self.app, "instances": [self.instance]}],
                "resolvedPath": self.app["path"],
                "complete": True,
            }
        if method == "windows":
            if not self.windows:
                self.windows = [
                    {
                        "ref": {"observationId": data["observationId"], "index": i},
                        "title": "Draft",
                        "modal": False,
                        "foreground": i == 1,
                    }
                    for i in (1, 2)
                ]
            return {"ok": True, "windows": self.windows, "complete": True}
        if method == "observe":
            self.observed.set()
            if self.block_observe:
                await cancel.wait()
                return {
                    "ok": False,
                    "error": {"code": "cancelled", "message": "Stopped"},
                }
            target = data.get("window")
            result = {"ok": True, "complete": self.complete, "focusedWindow": target}
            if not data["options"]["tree"]:
                return result
            nodes = []
            for index, (name, role, parent) in enumerate(
                [
                    ("Draft", "window", None),
                    ("Form", "group", 1),
                    ("Title", "textField", 2),
                    ("Apply", "button", 2),
                    ("Title", "textField", 1),
                ],
                1,
            ):
                node = {
                    "index": index,
                    "parent": parent,
                    "role": role,
                    "name": name,
                    "window": target,
                    "bounds": None,
                    "state": {"enabled": True},
                }
                if index == 3:
                    node["value"] = self.value
                if data.get("previousObservationId") and not (
                    self.replaced and index == 3
                ):
                    node["previousIndex"] = index
                nodes.append(node)
            return {**result, "nodes": nodes}
        if method == "handoff":
            self.control = "user"
        if method == "down":
            self.pending_release[cell_id] = {
                "target": data["target"],
                "route": "direct",
                "uncertain": False,
                **data["input"],
            }
        if method in ("up", "releaseAll", "closeSession"):
            if data.get("onlyCell"):
                self.pending_release.pop(cell_id, None)
            else:
                self.pending_release.clear()
        if method == "forget":
            return {"ok": True}
        return {
            "ok": True,
            "effect": self.effect,
            "held": list(self.pending_release.values()),
        }

    async def call(self, cell, method, *args, accept=True, expected="SUCCESS"):
        ctx = SimpleNamespace(
            session_id=self.runtime.session_id,
            code_cell_id=cell.cell_id,
            tool_call_id=random_id("call"),
        )
        result = await self.runtime.invoke(
            arguments={"method": method, "args": list(args)},
            invocation_context=ctx,
        )
        try:
            assert result.state == expected, (method, result)
            if accept and result.acceptance_succeeded:
                await result.acceptance_succeeded()
        finally:
            if result.acceptance_finished:
                result.acceptance_finished()
        return result.content

    async def discover(self, cell):
        listing = await self.call(cell, "windows", {"path": "/alias/Editor.app"})
        return [row.value["target"]["windowId"] for row in listing.content]

    @property
    def count(self):
        return Counter(name for name, _ in self.calls)


def test_only_cells_using_the_desktop_delay_idle_without_changing_selection():
    async def run():
        desk = Desktop()
        first, second, other = desk.cell(), desk.cell(), desk.cell()
        await desk.call(other, "status")
        a, _ = await desk.discover(first)
        await desk.discover(second)
        await desk.call(first, "select", {"windowId": a})
        desk.runtime.report_idle_if_settled()
        await desk.runtime.cell_finished(first.cell_id, success=True)
        assert not desk.idle
        await desk.runtime.cell_finished(second.cell_id, success=False)
        assert desk.idle == [desk.runtime.session_id]
        assert desk.runtime.selection.target["windowId"] == a
        await desk.runtime.cell_finished(other.cell_id, success=True)
        assert desk.idle == [desk.runtime.session_id]

    asyncio.run(run())


def test_discovery_targets_are_reusable_and_only_known_window_ownership_is_inherited():
    class Editor(Desktop):
        async def request(self, **kwargs):
            reply = await super().request(**kwargs)
            if kwargs["method"] == "observe":
                if not kwargs["data"].get("window"):
                    reply["nodes"][0]["window"] = self.windows[0]["ref"]
                reply["nodes"][-1]["window"] = None
            return reply

    async def run():
        desk = Editor()
        cell = desk.cell()
        applications = await desk.call(cell, "apps")
        app = dict(applications.content[0].value["instances"][0]["target"])
        listing = await desk.call(cell, "windows", app)
        first, second = [dict(row.value["target"]) for row in listing.content]
        assert first != second
        selection = await desk.call(cell, "select", app, {"tree": "nodes"})
        assert selection.public_fields["target"] == app
        assert selection.content[1].value["windowId"] == first["windowId"]

        await desk.call(cell, "select", first)
        found = await desk.call(
            cell, "waitFor", {"window": {"title": "Draft"}}, {"timeoutMs": 0}
        )
        assert found.public_fields["meta"]["satisfied"]
        assert "target" not in found.public_fields and cell.selection.target == first
        other = dict(found.content[1].value["target"])
        selected = await desk.call(cell, "select", other, {"tree": "nodes"})
        assert selected.public_fields["target"] == second
        assert "windowId" not in selected.content[1].value
        assert selected.content[-1].value["windowId"] is None
        await desk.runtime.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    "path", ["/opt/editor", r"D:\Apps\Editor.exe", r"\\host\apps\editor.exe"]
)
def test_application_paths_and_window_targets_preserve_selection_scope(path):
    async def run():
        desk = Desktop()
        desk.app["path"] = path
        cell = desk.cell()
        try:
            await desk.call(cell, "windows", path, expected="APPLICATION_ERROR")
            assert not desk.count["windows"]
            listing = await desk.call(cell, "windows", {"path": path})
            target = dict(listing.content[0].value["target"])
            await desk.call(cell, "select", target)
            original = cell.selection
            for bad in (
                target,
                {"target": target},
                {
                    "kind": "DESKTOP_INSTANCE",
                    "instanceId": target["instanceId"],
                },
            ):
                await desk.call(cell, "windows", bad, expected="APPLICATION_ERROR")
            assert desk.count["windows"] == 1 and cell.selection is original
            scoped = await desk.call(cell, "windows")
            explicit = await desk.call(
                cell, "windows", {"instanceId": target["instanceId"]}
            )
            assert scoped.content == explicit.content == listing.content
        finally:
            await desk.runtime.aclose()

    asyncio.run(run())


def test_launch_exposes_exact_instance_or_resolvable_candidates_and_action_schema_is_usable():
    class Editor(Desktop):
        multiple = False

        async def request(self, **kwargs):
            if kwargs["method"] == "launch":
                running = [self.instance]
                if self.multiple:
                    running.append({**self.instance, "pid": 102})
                return {
                    "ok": True,
                    "instances": running,
                    "outcome": "reused",
                    "effect": self.effect,
                }
            if kwargs["method"] == "actionSchema":
                return {
                    "ok": True,
                    "parameters": {"type": "object", "required": ["value"]},
                }
            return await super().request(**kwargs)

    async def run():
        desk = Editor()
        cell = desk.cell()
        started = await desk.call(cell, "launch", "Editor")
        instance = dict(started.public_fields["target"])
        assert not started.content
        desk.multiple = True
        choices = await desk.call(cell, "launch", instance)
        assert "target" not in choices.public_fields
        one, two = [dict(row.value["target"]) for row in choices.content]
        assert one == instance and one != two
        windows = await desk.call(cell, "windows", two)
        assert all(
            part.value["target"]["instanceId"] == two["instanceId"]
            for part in windows.content
        )
        schema = await desk.call(cell, "actionSchema", "Set")
        validator = Draft202012Validator(schema.content[0].value)
        assert validator.is_valid({"value": 0}) and not validator.is_valid({})
        await desk.runtime.aclose()

    asyncio.run(run())


def test_selection_requires_accepted_result_and_model_evidence_even_for_locator_writes():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, b = await desk.discover(cell)
        failed = await desk.call(cell, "select", "Editor", expected="APPLICATION_ERROR")
        assert [r.value["target"]["windowId"] for r in failed.content[1:]] == [a, b]
        assert desk.runtime.selection is None and not desk.count["observe"]
        await desk.call(cell, "select", {"windowId": a}, accept=False)
        assert desk.runtime.selection is None
        await desk.call(cell, "select", {"windowId": b})
        assert desk.runtime.selection.target["windowId"] == b
        new = desk.cell()
        status = await desk.call(new, "status")
        assert status.public_fields["target"]["windowId"] == b
        assert not status.public_fields["meta"]["selectionConfirmed"]
        await desk.call(new, "observe")
        await desk.call(new, "invoke", {"name": "Apply"}, expected="APPLICATION_ERROR")
        assert desk.runtime.has_current_selection(new.cell_id)
        listing = await desk.call(new, "windows", expected="APPLICATION_ERROR")
        assert "target" not in listing.public_fields
        await desk.call(new, "pressKey", "Enter", expected="APPLICATION_ERROR")
        confirmed = desk.cell(visible=new)
        await desk.call(confirmed, "invoke", {"name": "Apply"})
        assert desk.count["pressKey"] == 0 and desk.count["invoke"] == 1
        (invocation,) = (data for name, data in desk.calls if name == "invoke")
        assert invocation["target"]["windowId"] == b
        assert desk.calls[-1] == (
            "forget",
            {"observationIds": [invocation["element"]["observationId"]]},
        )
        await desk.call(confirmed, "select", {"windowId": a}, accept=False)
        await desk.call(confirmed, "invoke", 4, expected="APPLICATION_ERROR")
        assert (
            desk.runtime.selection.target["windowId"] == b and desk.count["invoke"] == 1
        )
        await desk.runtime.aclose()
        assert not desk.stop and desk.count["closeSession"] == 1

    asyncio.run(run())


def test_selection_publication_fences_queued_actions_and_late_cells_across_aba():
    async def run():
        desk = Desktop()
        first = desk.cell()
        a, b = await desk.discover(first)
        await desk.call(first, "select", {"windowId": a})
        captured = ComputerInput(first.selection, None)
        left, right, stale = [desk.cell(visible=first) for _ in range(3)]
        ctx = SimpleNamespace(
            session_id=desk.runtime.session_id,
            code_cell_id=left.cell_id,
            tool_call_id=random_id("call"),
        )
        accepted = await desk.runtime.invoke(
            arguments={"method": "select", "args": [{"windowId": b}]},
            invocation_context=ctx,
        )
        assert desk.runtime.selection is first.selection
        queued = asyncio.create_task(
            desk.call(right, "select", {"windowId": a}, expected="APPLICATION_ERROR")
        )
        click = asyncio.create_task(
            desk.call(stale, "click", 4, expected="APPLICATION_ERROR")
        )
        await asyncio.sleep(0)
        assert not queued.done() and not click.done()
        await accepted.acceptance_succeeded()
        accepted.acceptance_finished()
        await asyncio.gather(queued, click)
        await desk.call(left, "select", {"windowId": a})
        late = desk.cell(frozen=captured)
        stale_status = await desk.call(late, "status")
        assert stale_status.public_fields["target"] == left.selection.target
        assert not stale_status.public_fields["meta"]["selectionConfirmed"]
        assert not desk.runtime.has_current_selection(late.cell_id)
        await desk.call(late, "select", {"windowId": b}, expected="APPLICATION_ERROR")
        await desk.call(first, "invoke", 4, expected="APPLICATION_ERROR")
        assert not desk.count["click"] and not desk.count["invoke"]
        assert (
            desk.runtime.selection is left.selection
            and left.selection is not first.selection
        )

    asyncio.run(run())


def test_unshared_observation_cannot_target_a_click_but_same_cell_reselection_can():
    async def run():
        desk = Desktop()
        first = desk.cell()
        a, _ = await desk.discover(first)
        await desk.call(first, "select", {"windowId": a})
        silent = desk.cell(visible=first)
        hidden = await desk.call(silent, "observe")
        next_cell = desk.cell(visible=first)
        ref = {
            "observationId": hidden.public_fields["meta"]["observationId"],
            "index": 4,
        }
        failed = await desk.call(next_cell, "click", ref, expected="APPLICATION_ERROR")
        assert failed.public_fields["target"] == first.selection.target
        assert desk.count["click"] == 0 and next_cell.current is first.current
        fresh = await desk.call(next_cell, "select", {"windowId": a}, {"tree": "nodes"})
        (button,) = (p.value for p in fresh.content[1:] if p.value["role"] == "button")
        await desk.call(next_cell, "click", button["index"])
        assert desk.count["click"] == 1
        assert desk.calls[-1][1]["at"]["element"] == {
            "observationId": fresh.public_fields["meta"]["observationId"],
            "index": button["index"],
        }

    asyncio.run(run())


@pytest.mark.parametrize("code", ["stale_target", "stale_observation"])
def test_only_stale_target_requires_a_new_cell_and_selection(code):
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, b = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        request = desk.request

        async def stale(**kwargs):
            reply = await request(**kwargs)
            if kwargs["method"] == "click":
                reply.update(ok=False, error={"code": code, "message": "Unavailable"})
                reply["effect"] = {**reply["effect"], "dispatch": "none"}
            return reply

        desk.request = stale
        failed = await desk.call(cell, "click", 4, expected="APPLICATION_ERROR")
        assert failed.public_fields["meta"]["effect"]["dispatch"] == "none"
        if code == "stale_target":
            await desk.call(cell, "observe", expected="CANCELLED")
            assert desk.runtime.selection is None
            cell = desk.cell()
            await desk.call(cell, "select", {"windowId": b})
        else:
            await desk.call(cell, "observe")
            assert cell.selection.target["windowId"] == a
        await desk.call(cell, "invoke", 4)
        assert (
            desk.calls[-1][1]["element"]["observationId"] == cell.current.observation_id
        )
        assert desk.count["click"] == desk.count["invoke"] == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "method,arg,code",
    [
        ("click", 4, "obstructed"),
        ("typeText", "example", "wrong_focus"),
    ],
)
def test_new_receiver_is_selectable_without_retargeting_or_repeating_input(
    method, arg, code
):
    async def run():
        desk = Desktop()
        cell = desk.cell()
        parent, other = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": parent})
        request = desk.request
        modal = None

        async def blocked(**kwargs):
            nonlocal modal
            result = await request(**kwargs)
            if kwargs["method"] == method:
                modal = {
                    "ref": {
                        "observationId": kwargs["data"]["observationId"],
                        "index": 3,
                    },
                    "title": "Confirm",
                    "modal": True,
                    "parent": desk.windows[0]["ref"],
                }
                return {
                    "ok": False,
                    "error": {"code": code, "message": "blocked"},
                    "effect": {**desk.effect, "dispatch": "none"},
                    "receiverWindow": modal,
                }
            if kwargs["method"] == "elementAt":
                return {
                    "ok": True,
                    "complete": False,
                    "node": None,
                    "receiverWindow": modal,
                }
            if kwargs["method"] == "observe" and modal:
                result["windows"] = [
                    *desk.windows,
                    modal,
                    {**modal, "ref": {**modal["ref"], "index": 4}, "visible": False},
                    {
                        **modal,
                        "ref": {**modal["ref"], "index": 5},
                        "parent": desk.windows[1]["ref"],
                    },
                ]
                result["focusedWindow"] = modal["ref"]
            return result

        desk.request = blocked
        failure = await desk.call(cell, method, arg, expected="APPLICATION_ERROR")
        assert failure.public_fields["target"]["windowId"] == parent
        assert failure.public_fields["meta"]["effect"]["dispatch"] == "none"
        candidate = failure.content[1].value
        assert candidate["parentId"] == parent and candidate["modal"]
        assert candidate["target"]["windowId"] not in {parent, other}
        observed = await desk.call(cell, "observe")
        meta = observed.public_fields["meta"]
        assert meta["complete"] and [
            part.value for part in observed.content if part.type == "object"
        ] == [candidate]
        assert meta["focusedWindowId"] == candidate["target"]["windowId"]
        assert desk.runtime.selection.target["windowId"] == parent
        hit = await desk.call(cell, "elementAt", {"normalized": [500, 500]})
        assert not hit.public_fields["meta"]["complete"]
        assert (
            hit.content[0].value["match"] is None and hit.content[-1].value == candidate
        )
        assert cell.current.observation_id == meta["observationId"]
        chosen = await desk.call(cell, "select", dict(candidate["target"]))
        assert (
            chosen.public_fields["target"]["windowId"]
            == candidate["target"]["windowId"]
        )
        modal = None
        again = await desk.call(cell, "select", {"windowId": parent})
        assert all(part.type != "object" for part in again.content)
        assert desk.count[method] == 1

    asyncio.run(run())


def test_unfocused_nonmodal_candidate_between_observations_is_reusable_without_switching():
    class Editor(Desktop):
        async def request(self, **kwargs):
            reply = await super().request(**kwargs)
            if kwargs["method"] == "observe":
                reply["windows"] = self.windows
            return reply

    async def run():
        desk = Editor()
        first = desk.cell()
        parent, other = await desk.discover(first)
        for row in desk.windows:
            row["visible"] = True
        selected = await desk.call(first, "select", {"windowId": parent})
        assert all(p.type != "object" for p in selected.content)
        cell = desk.cell(visible=first)
        await desk.call(cell, "click", 4)
        for i, properties in enumerate(
            [
                {},
                {"visible": False},
                {"minimized": True},
                {"onCurrentDesktop": False},
                {"parent": desk.windows[1]["ref"]},
                {"parent": desk.windows[0]["ref"]},
            ],
            start=3,
        ):
            desk.windows.append(
                {
                    **desk.windows[1],
                    "title": "",
                    "ref": {**desk.windows[1]["ref"], "index": i},
                    **properties,
                }
            )
        before = desk.count
        observed = await desk.call(cell, "observe", {"tree": "full"})
        assert desk.count - before == {"observe": 1}
        assert observed.public_fields["target"] == selected.public_fields["target"]
        popup, child = [p.value for p in observed.content if p.type == "object"]
        assert popup["parentId"] is None and not popup["modal"]
        assert popup["target"]["windowId"] not in {parent, other}
        assert child["parentId"] == parent
        again = await desk.call(cell, "observe")
        assert [p.value for p in again.content if p.type == "object"] == [child]
        assert desk.runtime.selection.target["windowId"] == parent
        bound = await desk.call(cell, "select", dict(popup["target"]))
        assert bound.public_fields["target"] == popup["target"]
        assert desk.count["click"] == 1

    asyncio.run(run())


def test_windows_warns_about_missing_selection_only_for_complete_matching_instance():
    class Editor(Desktop):
        async def request(self, **kwargs):
            reply = await super().request(**kwargs)
            if kwargs["method"] == "windows":
                reply["complete"] = self.complete
            return reply

    async def run():
        desk = Editor()
        cell = desk.cell()
        a, b = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        desk.windows.pop(0)
        other = desk.runtime.inventory.app(
            {"app": desk.app, "instances": [{**desk.instance, "pid": 202}]}
        )["instances"][0]["target"]
        unrelated = await desk.call(cell, "windows", other)
        assert [p.type for p in unrelated.content] == ["object"]
        desk.complete = False
        partial = await desk.call(cell, "windows")
        assert not partial.public_fields["meta"]["complete"]
        assert [p.type for p in partial.content] == ["object"]
        desk.complete = True
        full = await desk.call(cell, "windows")
        assert full.public_fields == {"meta": {"complete": True}}
        assert [p.type for p in full.content] == ["object", "text"]
        assert full.content[0].value["target"]["windowId"] == b
        assert desk.runtime.selection.target["windowId"] == a

    asyncio.run(run())


def test_system_prompt_is_transient_and_independent_of_grants_and_sent_input():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        parent, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": parent})
        request = desk.request

        async def prompt(**kwargs):
            return {**await request(**kwargs), "systemDialog": True}

        desk.request = prompt
        status = (await desk.call(cell, "status")).public_fields["meta"]
        assert status["systemDialog"] and status["control"] == "agent"
        assert set(status["grants"].values()) == {"granted"}
        assert "requiredGrant" not in status
        click = await desk.call(cell, "click", 4)
        assert click.public_fields["meta"]["systemDialog"] and click.content
        assert click.public_fields["meta"]["effect"] == desk.effect
        desk.request = request
        for match in (False, None, True):
            desk.effect = {**desk.effect, "via": "accessibility", "valueMatches": match}
            edit = await desk.call(cell, "setValue", 3, "new")
            meta = edit.public_fields["meta"]
            assert (
                not meta.get("systemDialog") and meta["effect"]["valueMatches"] is match
            )
            assert edit.content and meta["effect"]["dispatch"] == "sent"
        assert desk.count["click"] == 1 and desk.count["setValue"] == 3

    asyncio.run(run())


def test_missing_capture_allows_tree_recovery_without_guessing_a_pixel_or_switching():
    async def run():
        desk = Desktop()
        request = desk.request

        async def denied(**kwargs):
            reply = await request(**kwargs)
            if (
                kwargs["method"] == "observe"
                and kwargs["data"]["options"]["screenshot"]
            ):
                reply.update(requiredGrant="capture")
                if not kwargs["data"]["options"]["tree"]:
                    reply.update(
                        ok=False,
                        error={"code": "permission_required", "message": "Denied"},
                    )
            return reply

        desk.request = denied
        cell = desk.cell()
        a, b = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        partial = await desk.call(cell, "observe", {"screenshot": True})
        meta = partial.public_fields["meta"]
        assert meta["requiredGrant"] == "capture"
        assert (
            not meta["complete"]
            and meta["focusedWindowId"] == a
            and meta["focusedIndex"] is None
        )
        before = list(desk.calls)
        for method, arg in (
            ("click", [2, 3]),
            ("click", {"pixel": [2, 3], "observationId": meta["observationId"]}),
            ("pixels", meta["observationId"]),
        ):
            failed = await desk.call(cell, method, arg, expected="APPLICATION_ERROR")
            assert (
                failed.public_fields["meta"]["observationId"] == meta["observationId"]
            )
        assert desk.calls == before
        await desk.call(cell, "click", 4)
        assert (
            desk.calls[-1][1]["at"]["element"]["observationId"] == meta["observationId"]
        )
        for method, args in (
            ("observe", [{"tree": False, "screenshot": True}]),
            ("select", [{"windowId": b}, {"tree": False, "screenshot": True}]),
        ):
            failed = await desk.call(cell, method, *args, expected="APPLICATION_ERROR")
            assert failed.public_fields["meta"]["requiredGrant"] == "capture"
            assert cell.current.observation_id == meta["observationId"]
        await desk.call(cell, "click", 4, expected="APPLICATION_ERROR")
        assert (
            desk.count["click"] == 1 and desk.runtime.selection.target["windowId"] == a
        )
        selected = await desk.call(
            cell, "select", {"windowId": b}, {"screenshot": True}
        )
        meta = selected.public_fields["meta"]
        assert meta["requiredGrant"] == "capture" and not meta["complete"]
        assert selected.public_fields["target"]["windowId"] == b
        assert cell.tree and not cell.image and not cell.failed_select
        # A missing image cannot disqualify a complete text baseline.
        desk.value = "edited"
        change = await desk.call(
            cell,
            "waitFor",
            {
                "changed": {"name": "Title", "within": {"name": "Form"}},
                "field": "value",
                "since": meta["observationId"],
            },
            {"timeoutMs": 0},
        )
        assert change.public_fields["meta"]["satisfied"]
        await desk.call(cell, "click", [0, 0], expected="APPLICATION_ERROR")
        await desk.call(cell, "click", 4)
        assert desk.calls[-1][1]["target"] == selected.public_fields["target"]
        assert desk.count["click"] == 2

    asyncio.run(run())


def test_text_only_delivery_allows_reading_pixels_but_not_blind_shorthand_or_stale_clicks():
    async def run():
        desk = Desktop()
        request = desk.request
        buffer = BytesIO()
        color = (19, 72, 43, 255)
        Image.new("RGBA", (2, 2), color).save(buffer, "PNG")

        async def capture(**kwargs):
            reply = await request(**kwargs)
            if (
                kwargs["method"] == "observe"
                and kwargs["data"]["options"]["screenshot"]
            ):
                region = {"x": 0, "y": 0, "width": 2, "height": 2}
                reply.update(
                    frame={"width": 2, "height": 2, "region": region},
                    pngBase64=base64.b64encode(buffer.getvalue()).decode(),
                )
            return reply

        desk.request = capture
        desk.runtime.image_validator = HostPromptImageValidator()
        first = desk.cell()
        a, _ = await desk.discover(first)
        try:
            await desk.call(first, "select", {"windowId": a}, {"screenshot": True})
        finally:
            await desk.runtime.image_validator.aclose()
        proof = VisibleObservation(
            first.selection.evidence, first.current, tree=True, image=False
        )
        second = desk.cell(frozen=ComputerInput(first.selection, proof))
        failed = await desk.call(second, "click", [1, 1], expected="APPLICATION_ERROR")
        observation = failed.public_fields["meta"]["observationId"]
        pixels = await desk.call(
            second, "pixels", observation, {"x": 1, "y": 1, "width": 1, "height": 1}
        )
        assert base64.b64decode(pixels.content[0].value["rgbaBase64"]) == bytes(color)
        point = {"observationId": observation, "pixel": [1, 1]}
        await desk.call(second, "click", point)
        assert desk.calls[-1][1]["at"] == point
        await desk.call(second, "observe")
        await desk.call(second, "click", point, expected="APPLICATION_ERROR")
        assert desk.count["click"] == 1 and desk.count["observe"] == 2

    asyncio.run(run())


def test_diff_uses_only_the_provider_visible_baseline_and_refreshes_refs_separately():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        initial = await desk.call(cell, "select", {"windowId": a})
        baseline = initial.public_fields["meta"]["observationId"]
        follow = desk.cell(visible=cell)
        desk.value = "B"
        silent = await desk.call(follow, "observe")
        desk.value = "C"
        final = await desk.call(follow, "observe")
        assert (
            silent.public_fields["meta"]["base"]
            == final.public_fields["meta"]["base"]
            == baseline
        )
        assert (
            final.public_fields["meta"]["observationId"]
            != silent.public_fields["meta"]["observationId"]
        )
        current = follow.current
        found = await desk.call(
            follow, "find", {"name": "Title", "within": 2}, {"unique": True}
        )
        assert found.content[0].value["matches"][0]["index"] == 3
        assert follow.current is current
        await desk.call(
            follow,
            "setValue",
            {"index": 3, "observationId": found.public_fields["meta"]["observationId"]},
            "D",
        )
        assert (
            desk.calls[-1][1]["element"]["observationId"]
            == found.public_fields["meta"]["observationId"]
        )
        await desk.call(follow, "invoke", 4)
        assert desk.calls[-1][1]["element"]["observationId"] == current.observation_id
        await desk.call(
            follow, "invoke", {"name": "Title"}, expected="APPLICATION_ERROR"
        )
        desk.complete = False
        await desk.call(
            follow, "invoke", {"name": "Apply"}, expected="APPLICATION_ERROR"
        )
        partial = await desk.call(follow, "observe")
        assert (
            partial.public_fields["meta"]["tree"] == "full"
            and not partial.public_fields["meta"]["complete"]
        )
        assert desk.count["invoke"] == 1

    asyncio.run(run())


def test_locators_depend_on_traversal_and_the_fields_that_can_change_the_match():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        request = desk.request
        extra = {"role": "textField", "name": None}

        async def partial(**kwargs):
            reply = await request(**kwargs)
            if kwargs["method"] == "observe":
                reply["nodes"][-1].update(extra)
                reply["nodes"][3].update(actions=["AXPress"], actionsPartial=True)
                reply["issues"] = ["Missing field on the last node"]
            return reply

        desk.request = partial
        selection = await desk.call(cell, "select", {"windowId": a})
        assert not selection.public_fields["meta"]["complete"]
        locator = {"role": "button", "name": "Apply"}
        found = await desk.call(cell, "find", locator, {"unique": True})
        assert found.public_fields["meta"]["complete"]
        await desk.call(cell, "invoke", locator)
        assert desk.count["invoke"] == 1
        known = await desk.call(cell, "find", {**locator, "action": "AXPress"})
        assert known.public_fields["meta"]["complete"]
        assert len(known.content[0].value["matches"]) == 1
        unknown = await desk.call(cell, "find", {**locator, "action": "AXPick"})
        assert not unknown.public_fields["meta"]["complete"]
        extra["role"] = "button"
        await desk.call(cell, "invoke", locator, expected="APPLICATION_ERROR")
        extra["role"] = "textField"
        desk.complete = False
        await desk.call(cell, "invoke", locator, expected="APPLICATION_ERROR")
        assert desk.count["invoke"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["native_error", "stale_target"])
def test_window_enumeration_keeps_other_instances_without_inferring_uniqueness(failure):
    async def run():
        desk = Desktop()
        cell = desk.cell()
        request = desk.request

        async def two_instances(**kwargs):
            reply = await request(**kwargs)
            if kwargs["method"] == "apps":
                reply["apps"][0]["instances"].insert(
                    0 if failure == "native_error" else 1, {**desk.instance, "pid": 202}
                )
            if kwargs["method"] == "windows":
                if kwargs["data"]["instance"]["pid"] == 202:
                    return {"ok": False, "error": {"code": failure, "message": "Busy"}}
                reply["windows"] = reply["windows"][:1]
            return reply

        desk.request = two_instances
        result = await desk.call(cell, "windows", "Editor")
        rows = [part.value for part in result.content if part.type == "object"]
        assert len(rows) == 1 and not result.public_fields["meta"]["complete"]
        for test, expected in (("present", True), ("absent", False), ("unique", False)):
            title = "Other" if test == "absent" else "Draft"
            condition = {"window": {"app": "Editor", "title": title}, "is": test}
            wait = await desk.call(cell, "waitFor", condition, {"timeoutMs": 0})
            meta = wait.public_fields["meta"]
            assert not meta["complete"] and meta["satisfied"] is expected
            if not expected:
                assert meta["reason"] == "incomplete"
        await desk.call(cell, "select", "Editor", expected="APPLICATION_ERROR")
        await desk.call(cell, "select", dict(rows[0]["target"]))
        assert cell.selection.target == rows[0]["target"]

    asyncio.run(run())


@pytest.mark.parametrize("gap", ["ancestor", "partial", "native_error"])
def test_wait_uses_the_next_read_after_a_transient_gap(gap):
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        baseline = cell.current.observation_id
        request = desk.request
        samples = []

        async def delayed(**kwargs):
            reply = await request(**kwargs)
            if kwargs["method"] == "observe":
                samples.append(kwargs["data"]["observationId"])
                if len(samples) == 1:
                    if gap == "ancestor":
                        reply["nodes"][1]["name"] = "Preparing"
                    elif gap == "partial":
                        reply["complete"] = False
                    else:
                        return {"ok": False, "error": {"code": gap, "message": "Busy"}}
                else:
                    reply["nodes"][2]["value"] = "updated"
            return reply

        desk.request = delayed
        locator = {"name": "Title", "within": {"name": "Form"}}
        condition = (
            {"element": locator}
            if gap == "ancestor"
            else {
                "changed": locator,
                "field": "value",
                "since": baseline,
            }
        )
        result = await desk.call(cell, "waitFor", condition, {"timeoutMs": 2000})
        meta = result.public_fields["meta"]
        assert meta["satisfied"] and meta["complete"] and len(samples) == 2
        assert (
            meta["observationId"] == samples[1]
            and cell.current.observation_id == baseline
        )
        assert (
            samples[0] not in cell.samples
            and samples[0] not in desk.runtime._native_samples
        )
        assert not desk.count["invoke"] and not desk.count["click"]

    asyncio.run(run())


def test_wait_timeout_distinguishes_unreadable_sample_from_revoked_permission():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        request = desk.request
        denied = False

        async def unavailable(**kwargs):
            result = await request(**kwargs)
            if kwargs["method"] != "observe":
                return result
            if denied:
                return {
                    "ok": False,
                    "error": {"code": "permission_required", "message": "Denied"},
                    "requiredGrant": "accessibility",
                }
            return {"ok": False, "error": {"code": "incomplete", "message": "Busy"}}

        desk.request = unavailable
        condition = {"element": {"role": "button"}, "is": "absent"}
        timed_out = await desk.call(cell, "waitFor", condition, {"timeoutMs": 0})
        meta = timed_out.public_fields["meta"]
        assert not meta["satisfied"] and not meta["complete"]
        assert meta["reason"] == "incomplete" and "observationId" not in meta
        assert set(cell.samples) == {cell.current.observation_id}
        denied = True
        refused = await desk.call(
            cell,
            "waitFor",
            condition,
            {"timeoutMs": 2000},
            expected="APPLICATION_ERROR",
        )
        assert refused.public_fields["meta"]["requiredGrant"] == "accessibility"
        assert desk.count["observe"] == 3

    asyncio.run(run())


def test_wait_checks_identity_known_values_and_partial_absence_without_replaying_actions():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        foreground = await desk.call(
            cell, "waitFor", {"foreground": a}, {"timeoutMs": 0}
        )
        assert foreground.public_fields["meta"]["satisfied"]
        assert not cell.selection
        await desk.call(cell, "select", {"windowId": a})
        ref = cell.current.observation_id
        condition = {
            "changed": {"name": "Title", "within": {"name": "Form"}},
            "field": "value",
            "since": ref,
        }
        desk.value = "new"
        changed = await desk.call(cell, "waitFor", condition, {"timeoutMs": 0})
        assert changed.public_fields["meta"]["satisfied"]
        assert cell.current.observation_id == ref
        desk.replaced = True
        await desk.call(
            cell, "waitFor", condition, {"timeoutMs": 0}, expected="APPLICATION_ERROR"
        )
        desk.complete = False
        absent = await desk.call(
            cell,
            "waitFor",
            {"element": {"name": "Other"}, "is": "absent"},
            {"timeoutMs": 0},
        )
        assert absent.public_fields["meta"]["reason"] == "incomplete"
        desk.complete = True
        missed = await desk.call(
            cell, "waitFor", {"element": {"name": "Other"}}, {"timeoutMs": 0}
        )
        assert missed.public_fields["meta"]["reason"] == "timeout"
        assert not desk.count["activate"] and not desk.count["invoke"]

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["locked", "interference", "takeover"])
def test_stop_while_sampling_cancels_wait_and_forgets_even_undelivered_native_references(
    reason,
):
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        first = cell.current.observation_id
        desk.observed.clear()
        desk.block_observe = True
        wait = asyncio.create_task(
            desk.call(
                cell,
                "waitFor",
                {"element": {"name": "Later"}},
                {"timeoutMs": 60000},
                expected="CANCELLED",
            )
        )
        await desk.observed.wait()
        last = desk.calls[-1][1]["observationId"]
        desk.stop(random_id("session"), "locked")
        assert desk.runtime.selection is not None
        desk.stop(None, reason)
        failure = await wait
        assert failure.public_fields["meta"].get("interference") == (
            ("user",) if reason == "takeover" else None
        )
        assert desk.runtime.selection is None
        await desk.runtime.cell_finished(cell.cell_id, success=False)
        assert [
            data["observationIds"] for name, data in desk.calls if name == "forget"
        ] == [[last], [first]]
        assert not desk.runtime._native_samples and not desk.runtime._cells

    asyncio.run(run())


def test_explicit_holds_follow_their_origins_and_release_survives_lost_selection():
    async def run():
        desk = Desktop()
        root = desk.cell()
        a, b = await desk.discover(root)
        await desk.call(root, "select", {"windowId": a})
        await desk.call(root, "down", {"key": "shift"})
        follow = desk.cell(visible=root)
        reminder = await desk.runtime.cell_finished(root.cell_id, success=True)
        assert reminder and a in reminder and "shift" in reminder
        await desk.call(follow, "down", {"key": "ArrowLeft"})
        await desk.runtime.cell_finished(follow.cell_id, success=False)
        assert set(desk.pending_release) == {root.cell_id}
        other = desk.cell()
        await desk.call(other, "select", {"windowId": b}, expected="APPLICATION_ERROR")
        assert desk.runtime.selection.target["windowId"] == a
        desk.stop(desk.runtime.session_id, "locked")
        await desk.call(other, "up", {"key": "shift"})
        await desk.call(other, "invoke", 4, expected="CANCELLED")
        assert (
            not desk.runtime.held
            and not desk.pending_release
            and not desk.count["invoke"]
        )

    asyncio.run(run())


def test_late_turn_cleanup_releases_only_the_stopped_cells_inputs():
    async def run():
        desk = Desktop()
        original = desk.cell()
        window, _ = await desk.discover(original)
        await desk.call(original, "select", {"windowId": window})
        await desk.call(original, "down", {"key": "shift"})
        await desk.runtime.cell_finished(original.cell_id, success=True)
        stopped = desk.runtime.stop()

        successor = desk.cell()
        await desk.call(successor, "select", {"windowId": window})
        await desk.call(successor, "down", {"key": "ArrowLeft"})
        await desk.runtime.release_stopped(stopped)
        assert set(desk.pending_release) == {successor.cell_id}
        assert [item["key"] for item in desk.runtime.held] == ["ArrowLeft"]
        await desk.call(successor, "up", {"key": "ArrowLeft"})
        assert not desk.pending_release

    asyncio.run(run())


def test_stop_remembers_a_pending_down_despite_an_earlier_empty_status():
    async def run():
        desk = Desktop()
        original = desk.cell()
        window, _ = await desk.discover(original)
        await desk.call(original, "select", {"windowId": window})
        sending, dispatched = asyncio.Event(), asyncio.Event()
        request = desk.request

        async def delayed(**kwargs):
            if kwargs["method"] == "down":
                sending.set()
                await dispatched.wait()
            return await request(**kwargs)

        desk.request = delayed
        press = asyncio.create_task(desk.call(original, "down", {"key": "shift"}))
        await sending.wait()
        await desk.call(desk.cell(), "status")
        assert not desk.runtime.held
        stopped = desk.runtime.stop()
        dispatched.set()
        await press
        assert set(desk.pending_release) == {original.cell_id}
        await desk.runtime.release_stopped(stopped)
        assert not desk.pending_release and not desk.runtime.held

    asyncio.run(run())


def test_compaction_preserves_target_for_review_only_and_releases_pressed_input():
    async def run():
        desk = Desktop()
        before = desk.cell()
        a, _ = await desk.discover(before)
        await desk.call(before, "select", {"windowId": a})
        await desk.call(before, "down", {"key": "shift"})
        previous = desk.runtime.selection
        assert await desk.runtime.compacted()
        assert (
            desk.runtime.selection is not previous
            and desk.runtime.selection.target == previous.target
        )
        assert not desk.pending_release
        await desk.call(before, "invoke", 4, expected="CANCELLED")
        after = desk.cell()
        await desk.call(
            after, "invoke", {"name": "Apply"}, expected="APPLICATION_ERROR"
        )
        reviewed = await desk.call(after, "observe")
        assert reviewed.public_fields["meta"]["tree"] == "full"
        await desk.call(after, "invoke", 4, expected="APPLICATION_ERROR")
        assert not desk.count["invoke"]

    asyncio.run(run())


def test_status_reports_control_without_sending_selection_and_invalidates_old_cells():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        for control, locked in (("agent", True), ("user", False)):
            await desk.call(cell, "select", {"windowId": a})
            status = await desk.call(cell, "status", {"keys": True})
            assert desk.calls[-1] == ("status", {"keys": True})
            assert status.public_fields["target"]["windowId"] == a
            assert status.public_fields["meta"]["selectionConfirmed"]
            desk.control, desk.locked = control, locked
            stopped = await desk.call(cell, "status")
            meta = stopped.public_fields["meta"]
            assert meta["control"] == control and meta["locked"] is locked
            assert not meta["selectionConfirmed"] and desk.runtime.selection is None
            count = desk.count["windows"]
            failure = await desk.call(cell, "windows", expected="CANCELLED")
            assert desk.count["windows"] == count
            assert failure.public_fields["meta"].get("interference") == (
                ("user",) if control == "user" else None
            )
            if locked:
                desk.locked = False
            else:
                desk.runtime.human_turn_started()
            assert desk.control == "agent"
            await desk.call(cell, "invoke", 4, expected="CANCELLED")
            cell = desk.cell()
            await desk.call(cell, "invoke", 4, expected="APPLICATION_ERROR")
        assert not desk.count["invoke"]
        await desk.call(cell, "select", {"windowId": a})
        await desk.call(cell, "invoke", 4)
        assert desk.count["invoke"] == 1

    asyncio.run(run())


def test_next_human_turn_never_restores_stopped_cells_or_prior_selection():
    async def run():
        desk = Desktop()
        old = desk.cell()
        a, _ = await desk.discover(old)
        await desk.call(old, "select", {"windowId": a})
        stale = desk.cell(visible=old)
        await desk.call(old, "handoff", "Please review")
        failure = await desk.call(
            stale, "select", {"windowId": a}, expected="CANCELLED"
        )
        assert failure.public_fields["meta"]["interference"] == ("user",)
        during = desk.cell()
        paused = await desk.call(during, "status")
        assert paused.public_fields["meta"]["control"] == "user"
        await desk.call(during, "releaseAll")
        delayed = desk.cell()
        desk.runtime.human_turn_started()
        assert desk.runtime.selection is None
        for cell in (old, stale, during, delayed):
            await desk.call(cell, "select", {"windowId": a}, expected="CANCELLED")
        new = desk.cell()
        status = await desk.call(new, "status")
        assert status.public_fields["meta"]["control"] == "agent"
        assert not status.public_fields["meta"]["selectionConfirmed"]
        await desk.call(new, "invoke", 4, expected="APPLICATION_ERROR")
        await desk.call(new, "select", {"windowId": a})
        follow = desk.cell(visible=old)
        await desk.call(follow, "invoke", 4, expected="APPLICATION_ERROR")
        assert not desk.count["invoke"]
        await desk.call(new, "invoke", 4)
        assert desk.count["invoke"] == 1

    asyncio.run(run())


def test_first_call_during_takeover_cannot_retry_from_the_old_cell_after_resume():
    async def run():
        desk = Desktop()
        desk.control = "user"
        old = desk.cell()
        failure = await desk.call(
            old, "windows", "Editor", expected="APPLICATION_ERROR"
        )
        assert failure.public_fields["meta"]["interference"] == ("user",)
        delayed = desk.cell()
        desk.runtime.human_turn_started()
        calls = list(desk.calls)
        for cell in (old, delayed):
            cancelled = await desk.call(cell, "windows", "Editor", expected="CANCELLED")
            assert cancelled.public_fields["meta"]["interference"] == ("user",)
        assert calls == desk.calls
        assert await desk.discover(desk.cell())

    asyncio.run(run())


def test_normal_human_turn_preserves_the_selection_held_input_and_live_cells():
    async def run():
        desk = Desktop()
        original = desk.cell()
        a, _ = await desk.discover(original)
        await desk.call(original, "select", {"windowId": a})
        await desk.call(original, "down", {"key": "shift"})
        desk.runtime.human_turn_started()
        assert desk.runtime.selection is original.selection
        assert desk.runtime.held == [desk.pending_release[original.cell_id]]
        await desk.call(original, "pressKey", "ArrowLeft")
        follow = desk.cell(visible=original)
        await desk.call(follow, "up", {"key": "shift"})
        await desk.call(follow, "invoke", 4)
        assert desk.count["pressKey"] == desk.count["invoke"] == 1
        assert not desk.runtime.held

    asyncio.run(run())


def test_long_cell_keeps_explicit_results_but_reclaims_internal_reads_and_budget():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, b = await desk.discover(cell)

        class Budget:
            live = 0
            full = False

            async def retain_data(self, cell_id, size):
                assert cell_id == cell.cell_id and size > 0
                if self.full:
                    return False
                self.live += size
                return True

            async def release_data(self, cell_id, size):
                assert cell_id == cell.cell_id and self.live >= size > 0
                self.live -= size

        budget = desk.runtime.code_mode = Budget()
        await desk.call(cell, "select", {"windowId": a})
        initial = cell.current.observation_id
        found = await desk.call(cell, "find", {"name": "Apply"})
        ref = {
            "index": 4,
            "observationId": found.public_fields["meta"]["observationId"],
        }
        expected = budget.live
        assert expected > 0
        for _ in range(50):
            await desk.call(cell, "invoke", {"name": "Apply"})
            assert (
                set(cell.samples)
                == desk.runtime._native_samples
                == {initial, ref["observationId"]}
            )
            assert budget.live == expected
        budget.full = True
        await desk.call(cell, "observe", expected="APPLICATION_ERROR")
        assert cell.current.observation_id == initial and budget.live == expected
        assert desk.runtime._native_samples == {initial, ref["observationId"]}
        await desk.call(cell, "invoke", ref)
        assert desk.calls[-1][1]["element"] == ref
        budget.full = False
        await desk.call(cell, "select", {"windowId": b})
        assert (
            set(cell.samples)
            == desk.runtime._native_samples
            == {cell.current.observation_id}
        )
        assert 0 < budget.live < expected
        await desk.call(cell, "invoke", ref, expected="APPLICATION_ERROR")
        assert desk.count["invoke"] == 51
        await desk.runtime.cell_finished(cell.cell_id, success=True)
        assert not desk.runtime._native_samples and not budget.live

    asyncio.run(run())


def test_disconnect_during_input_keeps_unknown_effect_and_revokes_the_selection():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        request = desk.request

        async def lost(**kwargs):
            result = await request(**kwargs)
            if kwargs["method"] == "invoke":
                raise ConnectionError
            return result

        desk.request = lost
        failed = await desk.call(cell, "invoke", 4, expected="APPLICATION_ERROR")
        assert failed.public_fields["meta"]["effect"]["dispatch"] == "unknown"
        assert not desk.runtime.selection and cell.revoked.is_set()
        assert desk.count["invoke"] == 1

    asyncio.run(run())


def test_release_reaches_device_while_a_wait_in_the_same_cell_is_still_reading():
    async def run():
        desk = Desktop()
        cell = desk.cell()
        a, _ = await desk.discover(cell)
        await desk.call(cell, "select", {"windowId": a})
        await desk.call(cell, "down", {"key": "shift"})
        desk.observed.clear()
        desk.block_observe = True
        waiting = asyncio.create_task(
            desk.call(
                cell,
                "waitFor",
                {"element": {"name": "Later"}},
                {"timeoutMs": 60000},
                expected="CANCELLED",
            )
        )
        await desk.observed.wait()
        try:
            # The test deadline catches a release queued behind the blocked read.
            await asyncio.wait_for(desk.call(cell, "releaseAll"), timeout=1)
            assert not desk.pending_release and not desk.runtime.held
            assert not waiting.done()
        finally:
            cell.cancelled.set()
            await waiting
        await desk.runtime.cell_finished(cell.cell_id, success=False)
        assert desk.count["releaseAll"] == 1

    asyncio.run(run())
