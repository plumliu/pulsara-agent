"""Computer Use §§7,10. Real QuickJS and sidecar with a process-local desktop double."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from pulsara_agent.code_mode import CodeModeError, CodeModeHost, CodeModeToolResult
from pulsara_agent.code_mode.output import project_output_record
from pulsara_agent.computer_use.schema import COMPUTER_METHODS
from pulsara_agent.identity import random_id
from pulsara_agent.ports.terminal_observation import CellOutputContent


class Desktop:
    def __init__(self):
        self.live = {}
        self.finished = []
        self.selection_failures = []
        self.bound = []
        self.reminder = None
        self.selected = False
        self.closed = False

    def cell_started(self, cell_id, snapshot, cancelled):
        self.live[cell_id] = snapshot, cancelled

    def select_failed(self, cell_id):
        self.selection_failures.append(cell_id)

    def has_current_selection(self, cell_id):
        return self.selected and cell_id in self.live

    def hold_reminder(self, cell_id):
        return self.reminder

    def capture_output(self, cell_id, record):
        assert cell_id in self.live
        if any("computer_parts" in value for value in record["values"]):
            return SimpleNamespace(bind=self.bound.append)

    async def cell_finished(self, cell_id, *, success):
        self.live.pop(cell_id, None)
        self.finished.append((cell_id, success))
        return self.reminder if success else None

    async def aclose(self):
        assert not self.live
        self.closed = True


async def start(host, source, invoke, *, catalog=None):
    return (await host.start(
        source=source,
        source_exec_attempt_id=random_id("attempt"),
        turn_id=random_id("turn"),
        snapshot=object(),
        tool_catalog={
            "decide": {},
            **({"computer": {}} if catalog is None else catalog),
        },
        invoke=invoke,
        decision_available=False,
    )).cell_id


async def drain(host, cell):
    records = []
    async with asyncio.timeout(10):
        while host.find_cell_snapshot(cell) is not None:
            lease = await host.lease_output(cell)
            if lease is not None:
                records.append(dict(lease.record))
                await host.acknowledge_output(lease)
            else:
                await asyncio.sleep(0.001)
    return records


def test_uncaught_cell_failure_distinguishes_prior_dispatch_without_retrying():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        calls = []

        async def invoke(call):
            method = call.arguments["method"]
            calls.append(method)
            if method == "windows":
                return CodeModeToolResult(
                    state="INVALID_ARGUMENTS",
                    error_code="INVALID_ARGUMENTS",
                    error_message="Invalid selector",
                    has_result=False,
                )
            return CodeModeToolResult(
                value={
                    "meta": {"status": "SUCCESS", "effect": {"dispatch": dispatch}},
                    "content": [],
                }
            )

        try:
            errors = []
            for dispatch in ("none", "sent", "none"):
                cell = await start(
                    host, "await computer.click(1); await computer.windows({});", invoke
                )
                (diagnostic,) = await drain(host, cell)
                assert diagnostic["kind"] == "error"
                errors.append(diagnostic["error"])
            before, sent, after = errors
            assert before["message"] == after["message"] != sent["message"]
            assert (
                before["code"] == sent["code"] == after["code"] == "INVALID_ARGUMENTS"
            )
            assert calls == ["click", "windows"] * 3
            dispatch = "sent"
            cell = await start(
                host,
                """
                await computer.click(1)
                try { await computer.windows({}) } catch (e) { return e.code }
            """,
                invoke,
            )
            (handled,) = await drain(host, cell)
            assert handled["kind"] == "return" and desktop.finished[-1] == (cell, True)
        finally:
            await host.aclose()

    asyncio.run(run())


def test_quiet_desktop_wait_advises_once_only_on_explicit_process_output():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        target = {"kind": "PROCESS", "process_id": random_id("process")}

        async def prepare(lease):
            kind, parts = project_output_record(lease.record)
            return CellOutputContent(
                lease.cell_id,
                lease.source_turn_id,
                lease.source_exec_attempt_id,
                lease.record_sequence,
                {"kind": kind, "content": parts},
            )

        host.set_output_preparer(prepare)

        async def invoke(call):
            return CodeModeToolResult(value=value)

        try:
            for selected, timeout, status, content, expected in (
                (True, 2, "RUNNING", [], True),
                (False, 2, "RUNNING", [], False),
                (True, 0, "RUNNING", [], False),
                (True, 2, "EXITED", [], False),
                (True, 2, "RUNNING", [{"type": "text", "value": "output"}], False),
            ):
                value = {
                    "target": target,
                    "meta": {"status": "SUCCESS", "process_status": status},
                    "content": content,
                }
                args = {"target": target, "action": "wait", "timeout_seconds": timeout}
                desktop.selected = selected
                catalog = {"manage_process": {}, "computer": {}}
                source = f"const r = await tools.manage_process({json.dumps(args)});"
                cell = await start(
                    host, source + "console.log(r); return r;", invoke, catalog=catalog
                )
                log, returned = await drain(host, cell)
                assert log["kind"] == "log" and returned["kind"] == "return"
                original = returned["content"]
                assert log["content"][: len(original)] == original
                assert len(log["content"]) == len(original) + int(expected)
                if expected:
                    assert json.loads(original[0]["value"]) == value
                    assert log["content"][-1]["type"] == "text"
                    assert log["content"][-1]["value"]
                    silent = await start(host, source, invoke, catalog=catalog)
                    assert await drain(host, silent) == []
        finally:
            await host.aclose()

    asyncio.run(run())


def test_single_directory_all_methods_diagnostics_and_submission_order():
    async def run():
        host, desktop, calls = CodeModeHost(), Desktop(), []
        host.set_computer_owner(desktop)
        hints = []
        deliver = host._deliver

        async def observe_reply(cell, pending, result):
            if pending.sequence is None:
                hints.append(result.value)
            await deliver(cell, pending, result)

        host._deliver = observe_reply

        async def invoke(call):
            assert call.tool_name == "computer"
            assert host.owns_invocation(call) and not host.owns_invocation(
                replace(call)
            )
            assert desktop.live[call.cell_id] == (call.snapshot, call.cancelled)
            calls.append(call)
            return CodeModeToolResult(value={})

        try:
            absent = await start(host, "return typeof computer;", invoke, catalog={})
            assert (await drain(host, absent))[0]["values"][0]["value"] == "undefined"
            assert not desktop.finished
            cell = await start(
                host,
                """
                if (tools.computer !== undefined || "computer" in tools ||
                    computer.call !== undefined || computer.raw !== undefined ||
                    !Object.isFrozen(computer) || Object.getPrototypeOf(computer) ||
                    Reflect.set(globalThis, "computer", {}) || Reflect.deleteProperty(globalThis, "computer") ||
                    Reflect.set(computer, "status", () => {}) || await computer !== computer)
                  throw Error("Computer directory is mutable or exposed twice");
                for (const f of [tools.computre, computer.obsevre]) {
                  try { await f() } catch(e) { console.log(e.name) }
                }
                const names = Object.keys(computer);
                if (!names.every(name => Object.isFrozen(computer[name]))) throw Error("mutable method");
                const work = names.map(name => computer[name]());
                if (!work.every(p => p instanceof Promise)) throw Error("expected promise");
                await Promise.all(work);
                const hit = [13, 24], options = {modifiers:["shift"]};
                const click = computer.click(hit, options);
                hit[0] = 99; options.modifiers[0] = "alt";
                await click;
                return names;
            """,
                invoke,
            )
            records = await drain(host, cell)
            assert [row["kind"] for row in records] == ["log", "log", "return"]
            assert hints == [None, "observe"]
            assert [row["values"][0]["value"] for row in records[:2]] == [
                "TypeError",
                "TypeError",
            ]
            assert records[2]["values"][0]["value"] == list(COMPUTER_METHODS)
            assert [call.arguments for call in calls] == [
                *({"method": method, "args": []} for method in COMPUTER_METHODS),
                {"method": "click", "args": [[13, 24], {"modifiers": ["shift"]}]},
            ]
            assert [call.sequence for call in calls] == list(range(1, len(calls) + 1))
            assert not any(host.owns_invocation(call) for call in calls)
            assert desktop.finished == [(cell, True)]
        finally:
            await host.aclose()
        assert desktop.closed

    asyncio.run(run())


def test_strict_arguments_and_failed_local_select_fence_next_submission():
    async def run():
        host, desktop, calls = CodeModeHost(), Desktop(), []
        host.set_computer_owner(desktop)

        async def invoke(call):
            calls.append(call.arguments)
            assert desktop.selection_failures == [call.cell_id]
            return CodeModeToolResult(value={"meta": {"status": "SUCCESS"}})

        try:
            cell = await start(
                host,
                r"""
              const cycle = {}; cycle.self = cycle;
              for (const value of [undefined, () => {}, Symbol(), NaN, Infinity, 2**53, 1n,
                  cycle, [,], new Date(), new Uint8Array(), "\ud800", "\0", {a:undefined},
                  {["__proto__"]:1}, {prototype:1}, {constructor:1}, {[Symbol()]:1}]) {
                const result = computer.select(value);
                if (!(result instanceof Promise)) throw Error("expected rejected Promise");
                try { await result } catch (e) {
                  if (e.name === "ToolError" && e.code === "invalid_arguments") continue;
                  throw e;
                }
                throw Error("Invalid argument reached the desktop");
              }
              await computer.status();
              return await computer.releaseAll();
            """,
                invoke,
            )
            assert [row["kind"] for row in await drain(host, cell)] == ["return"]
            assert calls == [
                {"method": "status", "args": []},
                {"method": "releaseAll", "args": []},
            ]
        finally:
            await host.aclose()

    asyncio.run(run())


def test_output_tracks_original_objects_during_single_serialization_only():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        observation = random_id("observation")
        body = {
            "meta": {
                "observationId": observation,
                "tree": "nodes",
                "status": "SUCCESS",
            },
            "content": [
                {"type": "text", "value": "header"},
                {"type": "object", "value": {"index": 1}},
            ],
        }

        async def invoke(_):
            return CodeModeToolResult(value=body)

        async def prepare(lease):
            return SimpleNamespace(
                record=lease.record,
                resource_quote=SimpleNamespace(canonical_expanded_bytes=0),
            )

        host.set_output_preparer(prepare)
        try:
            cell = await start(
                host,
                """
              const r = await computer.observe(), cloned = JSON.parse(JSON.stringify(r.content));
              let reads = 0;
              console.log(cloned, {get content(){ reads++; return [...r.content]; }});
              console.log([new Number(1), ...r.content]);
              console.log(new Proxy({0:cloned, 1:r.content}, {ownKeys:()=>["1","0"]}));
              Array.prototype.toJSON = function(){ return this; };
              Object.prototype.toJSON = function(){ return this; };
              if (reads !== 1) throw Error("re-evaluated getter");
              return r.content;
            """,
                invoke,
            )
            nested, boxed, reordered, original = await drain(host, cell)
            first, second = nested["values"]
            assert first == {"type": "value", "value": body["content"]}
            assert second["computer_parts"] == [
                [2, observation, 0],
                [3, observation, 1],
            ]
            for record in (boxed, reordered):
                assert "computer_parts" not in record["values"][0]
            assert original["values"][0]["computer_parts"] == [
                [1, observation, 0],
                [2, observation, 1],
            ]
            assert [item.record for item in desktop.bound] == [nested, original]
        finally:
            await host.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("explicit", [False, True])
def test_hold_warning_once_even_when_vm_produces_no_other_output(explicit):
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        warning = "Shift held on Fixture via direct. Use computer.releaseAll()."

        async def invoke(_):
            desktop.reminder = warning
            return CodeModeToolResult(
                value={"content": [{"type": "text", "value": warning}]}
            )

        try:
            code = 'const down = await computer.down({key:"shift"});'
            if explicit:
                code += "return down.content;"
            cell = await start(host, code, invoke)
            records = await drain(host, cell)
            assert len(records) == 1
            assert records[0]["kind"] == ("return" if explicit else "log")
            text = {"type": "text", "value": warning}
            assert records[0]["values"] == (
                [{"type": "value", "value": [text]}] if explicit else [text]
            )
            assert desktop.finished == [(cell, True)]
        finally:
            await host.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("cause", ["stop", "failure", "close", "sidecar"])
def test_cancel_and_cleanup_follow_inflight_effect_settlement(cause):
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        started, settled = asyncio.Event(), asyncio.Event()

        async def invoke(call):
            if call.arguments["method"] == "status":
                await started.wait()
                return CodeModeToolResult(value={})
            started.set()
            await call.cancelled.wait()
            assert not desktop.finished
            settled.set()
            return CodeModeToolResult(value={"meta": {"effect": {"dispatch": "sent"}}})

        try:
            script = 'await computer.down({key:"shift"});'
            if cause == "failure":
                script = 'computer.down({key:"shift"}); await computer.status(); throw Error("failed script");'
            cell = await start(host, script, invoke)
            await asyncio.wait_for(started.wait(), 5)
            if cause == "stop":
                await host.stop(cell)
            elif cause == "close":
                await host.aclose()
            elif cause == "sidecar":
                host._process.kill()
            await asyncio.wait_for(settled.wait(), 5)
            records = [] if cause == "close" else await drain(host, cell)
            if cause in {"stop", "close"}:
                assert not records
            else:
                assert [item["kind"] for item in records] == ["error", "tool_result"]
                assert records[1]["value"]["meta"]["effect"]["dispatch"] == "sent"
            assert desktop.finished == [(cell, False)]
        finally:
            await host.aclose()

    asyncio.run(run())


def test_rejected_output_after_completion_releases_only_the_finished_cells_inputs():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)

        async def invoke(_):
            return CodeModeToolResult(value={})

        try:
            cell = await start(
                host, 'await computer.down({key:"shift"}); return 1;', invoke
            )
            async with asyncio.timeout(5):
                while not desktop.finished:
                    await asyncio.sleep(0.001)
            lease = await host.lease_output(cell)
            await host.reject_output_delivery(
                lease, CodeModeError("failed", "output rejected")
            )
            assert not await drain(host, cell)
            assert desktop.finished == [(cell, True), (cell, False)]
        finally:
            await host.aclose()

    asyncio.run(run())


def test_batch_parameter_functions_cannot_submit_desktop_calls():
    from pulsara_agent.conversation_kernel.subagents.collaboration_contracts import (
        run_agent_parameters_schema,
    )

    async def run():
        host, calls = CodeModeHost(), []

        async def invoke(call):
            calls.append(call)
            return CodeModeToolResult(value={})

        try:
            cell = await start(
                host,
                """
                let desktop;
                try {
                  await tools.run_agent([{instruction: () => {
                    desktop = computer.status().catch(e => e.name);
                    return desktop;
                  }}]);
                } catch (e) {
                  return {callback:e.name, desktop:await desktop};
                }
            """,
                invoke,
                catalog={
                    "run_agent": {"parameters": run_agent_parameters_schema()},
                    "computer": {},
                },
            )
            records = await drain(host, cell)
            assert not calls
            assert records == [
                {
                    "kind": "return",
                    "values": [
                        {
                            "type": "value",
                            "value": {
                                "callback": "TypeError",
                                "desktop": "TypeError",
                            },
                        }
                    ],
                }
            ]
        finally:
            await host.aclose()

    asyncio.run(run())


def test_native_transfer_reuses_existing_budget_and_cancelled_reservation_is_released():
    async def run():
        host = CodeModeHost()
        started, settled = asyncio.Event(), asyncio.Event()

        async def invoke(_):
            started.set()
            await settled.wait()
            return CodeModeToolResult(value={})

        try:
            cell = await start(host, "await computer.status(); return 1;", invoke)
            await asyncio.wait_for(started.wait(), 5)
            charge = host.limits.cell_bytes // 2
            assert await host.retain_data(cell, charge)
            assert not await host.retain_data(cell, charge)
            await host.release_data(cell, charge)

            original = host._retain_data
            admitted, release = asyncio.Event(), asyncio.Event()

            async def delay(target, amount):
                accepted = await original(target, amount)
                admitted.set()
                await release.wait()
                return accepted

            host._retain_data = delay
            waiting = asyncio.create_task(host.retain_data(cell, charge))
            await asyncio.wait_for(admitted.wait(), 5)
            waiting.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert await host.retain_data(cell, charge)
            await host.release_data(cell, charge)
            settled.set()
            assert (await drain(host, cell))[0]["kind"] == "return"
            assert not await host.retain_data(cell, charge)
        finally:
            settled.set()
            await host.aclose()

    asyncio.run(run())


def test_host_close_joins_desktop_cleanup_and_terminal_outcome():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        saving, save = asyncio.Event(), asyncio.Event()
        closing, close = asyncio.Event(), asyncio.Event()

        async def outcome(*_):
            saving.set()
            await save.wait()

        async def desktop_close():
            closing.set()
            await close.wait()

        desktop.aclose = desktop_close
        host.set_outcome_saver(outcome)

        async def invoke(_):
            return CodeModeToolResult(value={})

        try:
            await start(host, "await computer.status();", invoke)
            await asyncio.wait_for(saving.wait(), 5)
            task = asyncio.create_task(host.aclose())
            await asyncio.sleep(0)
            assert not task.done()
            save.set()
            await asyncio.wait_for(closing.wait(), 5)
            assert not host.physical_close_complete
            close.set()
            await asyncio.wait_for(task, 5)
            assert host.physical_close_complete
        finally:
            save.set()
            close.set()
            await host.aclose()

    asyncio.run(run())


def test_queued_cell_captures_context_on_admission_and_stop_only_cancels_it():
    async def run():
        host, desktop = CodeModeHost(), Desktop()
        host.set_computer_owner(desktop)
        occupied, resume = asyncio.Event(), asyncio.Event()
        running = set()

        async def invoke(call):
            running.add(call.cell_id)
            if len(running) == host.limits.vm_slots:
                occupied.set()
            await resume.wait()
            return CodeModeToolResult(value={})

        try:
            for _ in range(host.limits.vm_slots):
                await start(host, "await computer.status();", invoke)
            await asyncio.wait_for(occupied.wait(), 5)
            queued = await start(host, "await computer.status();", invoke)
            assert (await host.wait_state(queued, 0))["state"] == "queued"
            _, signal = desktop.live[queued]
            await host.stop(queued)
            assert signal.is_set()
            assert desktop.finished == [(queued, False)]
            assert queued not in running and set(desktop.live) == running
            assert not any(cancel.is_set() for _, cancel in desktop.live.values())
        finally:
            resume.set()
            await host.aclose()

    asyncio.run(run())
