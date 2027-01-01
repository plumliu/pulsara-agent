"""Run real saved DeepSeek Flash high through Pulsara and the signed macOS test host.

.venv/bin/python -m computer_use.dogfood.run --output /tmp/pcu.json [--case edit]
Use --dry-run for one offline Host smoke test without Electron or desktop access.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import nullcontext
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
from time import monotonic
import traceback
from unittest.mock import patch

from pulsara_agent.capability.pulsara_home import require_pulsara_home
from pulsara_agent.conversation_kernel.host import KernelHostCore
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import PromptContent
from pulsara_agent.llm.model_catalog import ModelCatalogOwner, ModelsDevCatalogClient
from pulsara_agent.llm.model_connections import (
    ModelCallBinding,
    ReasoningEffortSelection,
    reasoning_selection_to_dict,
)
from pulsara_agent.llm.runtime import ModelRuntime
from pulsara_agent.ports.tool_execution import thaw_tool_json_object
from pulsara_agent.primitives.permission import PermissionMode
from pulsara_agent.settings import LocalSettingsStore, LocalSettingsUnavailable
from pulsara_agent.workspace_identity import HostWorkspaceInput
from tests.dogfood.run_compaction_request_start_dogfood import _rows
from tests.dogfood.run_ephemeral_products_dogfood import _RecordedBorrow
from tests.dogfood.run_kernel_image_input_dogfood import wire_images
from tests.dogfood.run_model_switch_handover_dogfood import _ReadOnlySettingsStore
from tests.dogfood.run_stop_chain_dogfood import Evidence, _now
from tests.support.dogfood_results import _phase_cell_outputs, _tool_trace

from .cases import BASE_CASES, PROMPTS, RULES, SCENARIOS, assess
from .isolation import SKILL_DIRS, isolated_cluster, restrict_tools

FEEDBACK = (
    "任务已经结束。请只根据刚才实际看到的 Pulsara 教程、工具返回和你的操作体验做一次简短复盘。"
    "不要再调用工具或操作电脑。文档中哪里让你有疑问、误解或多走了步骤？"
    "请指出具体页面或表述、遇到的实际问题、以及你建议替换的一句话或最短代码示例。"
    "区分文档问题、测试环境的限制和自己的疏忽。如果没有问题，直接说没有即可。"
)


def observe_model(case):
    """Leave ModelRuntime intact so concurrent title generation also uses its ordinary owner."""
    borrow = ModelRuntime.borrow_transport

    class Observed(_RecordedBorrow):
        record = None

        def open_stream(self, *, context):
            execution = super().open_stream(context=context)
            self.record = self.records[-1]
            self.record.update(
                phase="feedback" if "feedback" in case else "task",
                provider_input=self.record.pop("payload"),
                connection_id=self.call.binding.connection_id.value,
                model_id=self.call.target.fact.model_id,
                reasoning=reasoning_selection_to_dict(self.call.binding.reasoning),
                opened_at=_now(),
            )
            self.record["visible_images"] = len(
                wire_images(self.record["provider_input"], self.record["wire_api"])
            )
            return execution

        def close(self):
            super().close()
            if self.record is not None:
                self.record["closed_at"] = _now()

    def observed(owner, purpose_permit):
        return Observed(borrow(owner, purpose_permit), case["calls"])

    return patch.object(ModelRuntime, "borrow_transport", observed)


def observe_sdk(case, evidence):
    """Join each physical SDK attempt to the captured final wire plan, excluding headers."""
    from openai.resources.chat.completions import AsyncCompletions

    create = AsyncCompletions.create

    async def observed(owner, **payload):
        # A title request and the first ROOT request may overlap.
        call = next(
            c
            for c in reversed(case["calls"])
            if c["provider_input"]["messages"] == payload["messages"]
        )
        plan = call["provider_input"]
        same = all(payload.get(k) == v for k, v in plan.items())
        attempt = {
            "at": _now(),
            "matches_plan": same,
            "model": payload["model"],
            "reasoning_effort": payload.get("reasoning_effort"),
            "extra_body": payload.get("extra_body"),
        }
        if not same:
            attempt.update(messages=payload["messages"], tools=payload.get("tools"))
        call.setdefault("sdk_attempts", []).append(attempt)
        if (
            attempt["model"] != "deepseek-flash"
            or attempt["reasoning_effort"] != "high"
        ):
            raise RuntimeError("Unexpected provider target or reasoning effort")
        if call["purpose"] == "agent_model_loop":
            await asyncio.to_thread(evidence.save)
        try:
            return await create(owner, **payload)
        except Exception as exc:
            attempt["failure"] = {
                "message": str(exc),
                "body": getattr(exc, "body", None),
            }
            raise

    return patch.object(AsyncCompletions, "create", observed)


def observe_inline_returns(host, returns):
    """Observe typed launch records without interpreting display labels as JS returns."""
    start = host.start

    async def observed(*, launch_output=None, **kwargs):
        def capture_return(lease):
            launch_output(lease)
            if lease.content.storage_kind == "return":
                returns[lease.cell_id] = thaw_tool_json_object(lease.content.record)

        return await start(
            launch_output=capture_return if launch_output else None, **kwargs
        )

    return patch.object(host, "start", observed)


def capture(session, case, inline_returns):
    case["turns"] = _rows(
        session,
        "SELECT id,status,terminal_reason FROM pulsara_v3.turns WHERE session_id=%s ORDER BY accepted_at",
        (session.session_id,),
    )
    trace = case["trace"] = _tool_trace(session)
    cells = [row for row in trace if row["tool_name"] == "exec_cell"]
    case["cell_sources"] = [row["arguments"].get("code") for row in cells]
    ids = {
        row["result"]["target"]["cell_id"]
        for row in cells
        if row["result_state"] == "SUCCESS"
    }
    case["cell_outputs"] = _phase_cell_outputs(session, ids)
    case["inline_returns"] = {
        cell_id: record for cell_id, record in inline_returns.items() if cell_id in ids
    }


async def settle(session):
    # A Cell can emit after the first ROOT final and wake a successor turn.
    while True:
        if session.writer_unavailable:
            raise RuntimeError("Host writer unavailable before settlement")
        if await session.inspect_archive_idle():
            pending = await asyncio.to_thread(
                _rows,
                session,
                "SELECT id FROM pulsara_v3.prompt_queue_items WHERE session_id=%s AND status='PENDING'",
                (session.session_id,),
            )
            if not pending and await session.inspect_archive_idle():
                return
        await asyncio.sleep(0.05)


def check_run(case, binding, dry):
    calls = [call for call in case["calls"] if call["purpose"] == "agent_model_loop"]
    task_calls = [call for call in calls if call["phase"] == "task"]
    case["reply"] = (
        "".join(
            block["text"]
            for block in task_calls[-1]["normalized_blocks"]
            if block["kind"] == "text"
        )
        if task_calls
        else ""
    )
    if dry:
        desktop = [r for r in case["trace"] if r["tool_name"] == "computer"]
        case["checks"] = {
            "scope": any(
                row["tool_name"] == "exec_process"
                and row["result_state"] == "PERMISSION_DENIED"
                for row in case["trace"]
            ),
            "skills": {
                row["arguments"]["target"]["path"]
                for row in case["trace"]
                if row["tool_name"] == "read_file" and row["result_state"] == "SUCCESS"
            } == {str(d / "SKILL.md") for d in SKILL_DIRS},
            "logged_and_returned": [
                out["record"]["kind"] for out in case["cell_outputs"]
            ]
            == ["log", "return"],
            "offline": [r["arguments"]["method"] for r in desktop]
            == ["status", "select"]
            and desktop[0]["result"]["meta"]["connected"] is False
            and desktop[0]["result"]["meta"]["control"] == "unknown"
            and desktop[0]["result"]["meta"]["grants"]
            == {"accessibility": "unavailable", "capture": "unavailable"}
            and desktop[1]["result"]["meta"]["status"] == "ERROR",
        }
    else:
        assess(case)
        if feedback := case.get("feedback"):
            case["checks"]["tutorial_feedback"] = (
                bool(feedback.get("reply"))
                and feedback["idle"]
                and all(turn["status"] == "COMPLETED" for turn in feedback["turns"])
                and not feedback["tool_calls"]
                and case["after"] == feedback["before"]
            )
        case["checks"]["deepseek_flash_high"] = bool(calls) and all(
            call["connection_id"] == binding.connection_id.value
            and call["model_id"] == "deepseek-flash"
            and call["reasoning"] == {"kind": "effort", "value": "high"}
            and call.get("sdk_attempts")
            and all(
                attempt["matches_plan"]
                and attempt["reasoning_effort"] == "high"
                and attempt["model"] == "deepseek-flash"
                for attempt in call["sdk_attempts"]
            )
            for call in calls
        )
    case["checks"].update(
        root_completed=bool(case["turns"] and case["reply"])
        and all(row["status"] == "COMPLETED" for row in case["turns"]),
        delivered=bool(case["cell_sources"])
        and all(output["status"] == "CONSUMED" for output in case["cell_outputs"]),
        prefix=all(
            left["provider_input"].get("tools") == right["provider_input"].get("tools")
            and right["provider_input"]["messages"][
                : len(left["provider_input"]["messages"])
            ]
            == left["provider_input"]["messages"]
            for left, right in zip(calls, calls[1:])
        ),
        settled=case["idle"] and all(case["physical_close"].values()),
    )
    case["status"] = "passed" if all(case["checks"].values()) else "failed"


async def exercise(case, workspace, runtime, binding, rig, *, feedback=False):
    if rig is not None:
        case.update(before=await rig.state(), rig_events=rig.events)
    core = KernelHostCore.production(
        model_runtime=runtime, computer_host=None if rig is None else rig.computer_host
    )
    session = None
    try:
        session = await core.open_session(
            HostWorkspaceInput(
                workspace_kind="project",
                workspace_root=workspace,
                trust_workspace_mcp_config=False,
            )
        )
        case.update(
            session_id=session.session_id, host_session_id=session.host_session_id
        )
        await session.update_model_call_binding(binding)
        submitted = monotonic()
        inline_returns = {}
        try:
            with observe_inline_returns(session._code_mode, inline_returns):
                result = await session.run_turn(
                    PromptContent.text(case["prompt"]),
                    requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
                    command_id=random_id("command"),
                )
                case["first_final"] = result.final_text
                await settle(session)
        finally:
            case["task_seconds"] = monotonic() - submitted
            await asyncio.to_thread(capture, session, case, inline_returns)
            case["idle"] = await session.inspect_archive_idle()
        for turn in case["turns"]:
            runtime.assert_no_provider_borrows(
                session_id=session.session_id, turn_id=turn["id"]
            )
        if feedback:
            prompt = (
                FEEDBACK
                + "\n最后请单独回答一个假设情境，最多三句话，不调用工具。\n"
                + SCENARIOS[case["name"]]
            )
            review = case["feedback"] = {"prompt": prompt, "before": await rig.state()}
            with patch("computer_use.dogfood.isolation.allowed", return_value=False):
                reply = await session.run_turn(
                    PromptContent.text(prompt),
                    requested_permission_mode=PermissionMode.BYPASS_PERMISSIONS,
                    command_id=random_id("command"),
                )
                await settle(session)
            review["reply"] = reply.final_text
            review["idle"] = await session.inspect_archive_idle()
            review["turns"] = (
                await asyncio.to_thread(
                    _rows,
                    session,
                    "SELECT id,status,terminal_reason FROM pulsara_v3.turns WHERE session_id=%s ORDER BY accepted_at",
                    (session.session_id,),
                )
            )[len(case["turns"]) :]
            for turn in review["turns"]:
                runtime.assert_no_provider_borrows(
                    session_id=session.session_id, turn_id=turn["id"]
                )
            review["tool_calls"] = (await asyncio.to_thread(_tool_trace, session))[
                len(case["trace"]) :
            ]
    finally:
        await core.shutdown()
        if session is not None:
            case["physical_close"] = {
                "code_mode": session._code_mode.physical_close_complete,
                "node_children_stopped": session._code_mode.local_children_stopped,
                "decision_service": session._decision_service.physical_close_complete,
                "no_held_inputs": not session._computer.held,
                "provider_borrows_closed": all(
                    "closed_at" in call for call in case["calls"]
                ),
            }
        if rig is not None:
            case["after"] = await rig.state()


async def run_case(name, root, runtime, binding, evidence):
    dry = name == "offline"
    case = {
        "name": name,
        "started_at": _now(),
        "prompt": PROMPTS.get(name, "Offline smoke"),
        "status": "running",
        "calls": [],
    }
    evidence.data["cases"].append(case)
    evidence.save()
    print(f"Starting {name}", flush=True)
    started = monotonic()
    try:
        if dry:
            from .dry import offline_provider

            host = nullcontext()
            observer = offline_provider()
        else:
            from computer_use.rig import fixture_host

            host = fixture_host(
                windows={"same": "same", "region": "different"}.get(name, "single"),
                visible=name == "unconsumed",
                reject_first_mouse=name == "unconsumed",
            )
            observer = observe_sdk(case, evidence)
        workspace = root / name
        workspace.mkdir()
        (workspace / "AGENTS.md").write_text(RULES, encoding="utf-8")
        async with host as rig:
            if name == "region":
                await rig.state("cover", card="B")
            with (
                patch.dict(os.environ, HOME=str(root)),
                restrict_tools(workspace),
                observe_model(case),
                observer,
            ):
                await exercise(
                    case,
                    workspace,
                    runtime,
                    binding,
                    rig,
                    feedback=evidence.data["ask_feedback"],
                )
        check_run(case, binding, dry)
    except BaseException as exc:
        case.update(status="failed", failure=traceback.format_exc())
        if not isinstance(exc, Exception):
            raise
    finally:
        case.update(
            finished_at=_now(),
            elapsed_seconds=monotonic() - started,
            turn_count=len(case.get("turns", ())),
            model_calls=sum(
                call["purpose"] == "agent_model_loop" and call["phase"] == "task"
                for call in case["calls"]
            ),
        )
        evidence.save()
        print(
            json.dumps(
                {"case": name, "status": case["status"], "checks": case.get("checks")}
            ),
            flush=True,
        )


async def run(args):
    home = require_pulsara_home()
    try:
        saved = LocalSettingsStore(home / "local-settings.yaml").read()
    except LocalSettingsUnavailable as exc:
        # A chained YAML parse exception may quote a source line before a scrubber exists.
        raise RuntimeError(str(exc)) from None
    matches = [
        c
        for c in saved.model_connections
        if c.target.route_id == "deepseek"
        and c.target.model_id == "deepseek-flash"
        and c.target.wire_api.value == "openai_chat_completions"
    ]
    if not args.dry_run and (
        len(matches) != 1 or not saved.model_api_key(matches[0].id)
    ):
        raise RuntimeError(
            "One saved DeepSeek Flash Chat connection and credential are required"
        )
    output = args.output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.touch(mode=0o600, exist_ok=False)
    evidence = Evidence(output, saved, "" if args.dry_run else matches[0].base_url)
    report = evidence.data
    del report["sdk_requests"], report["calls"]
    names = (
        ["offline"] if args.dry_run else list(dict.fromkeys(args.case or BASE_CASES))
    )
    report.update(
        dry_run=args.dry_run,
        planned=names,
        workspace_rules=RULES,
        ask_feedback=args.feedback and not args.dry_run,
    )
    with patch.object(logging.getLogger(), "handlers", [evidence]):
        try:
            with isolated_cluster(report) as (root, pg):
                if args.dry_run:
                    from tests.support.model_config import (
                        test_model_runtime,
                        test_model_binding,
                    )

                    runtime = test_model_runtime(
                        wire_api="openai_chat_completions", postgres_dsn=pg.runtime_dsn
                    )
                    binding = test_model_binding(runtime)
                else:
                    settings = _ReadOnlySettingsStore(
                        replace(
                            saved,
                            postgres=pg,
                            input_suggestions_enabled=False,
                            cache_warming_enabled=False,
                        )
                    )
                    catalog = ModelCatalogOwner(ModelsDevCatalogClient())
                    await catalog.refresh()
                    runtime = ModelRuntime.production(
                        settings=settings, catalog=catalog
                    )
                    binding = ModelCallBinding(
                        matches[0].id, ReasoningEffortSelection("high")
                    )
                try:
                    runtime.freeze_resolution_snapshot().validate(binding)
                    report["status"] = "running"
                    for name in names:
                        await run_case(name, root, runtime, binding, evidence)
                finally:
                    await runtime.catalog.aclose()
            passed = sum(c["status"] == "passed" for c in report["cases"])
            report.update(
                completion_rate=passed / len(names),
                status="passed" if passed == len(names) else "failed",
            )
        except BaseException as exc:
            report.update(status="failed", failure=traceback.format_exc())
            if not isinstance(exc, Exception):
                raise
        finally:
            report["finished_at"] = _now()
            evidence.save()
    print(
        json.dumps(
            {"status": report["status"], "report": str(output)}, ensure_ascii=False
        )
    )
    return int(report["status"] != "passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Fresh path for the scrubbed JSON report",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--case", action="append", choices=tuple(PROMPTS), help="Repeat for a subset"
    )
    group.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--feedback",
        action="store_true",
        help="Ask for a tool-free tutorial review in each live session",
    )
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
