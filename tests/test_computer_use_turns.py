"""Only a newly started human ROOT request can end desktop takeover."""

import asyncio
from datetime import datetime, timezone

import pytest

from pulsara_agent.computer_use.transport import DesktopComputerHost
from pulsara_agent.conversation_kernel.request_execution import RequestExecutionStatus
from pulsara_agent.identity import random_id
from pulsara_agent.llm.input import PromptContent
from tests.test_round4_plan_host import _EnterPlanThenTextModel, _open_test_session
from tests.test_scheduled_tasks_host import create, settled
from tests.test_stage2_kernel_host_dogfood import _SteerModelPort

pytestmark = pytest.mark.postgres


async def _observe_starts(tmp_path, monkeypatch, database, model):
    monkeypatch.setenv("PULSARA_HOME", str(tmp_path / "home"))
    starts = []

    def emit(frame):
        assert frame == {"type": "computer-human-turn", "sessionId": session.session_id}
        starts.append(session.active_root_turn_id())

    core, session = await _open_test_session(
        tmp_path=tmp_path,
        model=model,
        postgres_dsn=database.runtime_dsn,
        monkeypatch=monkeypatch,
        computer_host=DesktopComputerHost(emit),
    )
    return core, session, starts


def test_desktop_human_turn_excludes_steer_rejection_and_scheduled_start(
    tmp_path, monkeypatch, stage2_migrated_postgres_database
):
    async def scenario():
        model = _SteerModelPort()
        core, session, starts = await _observe_starts(
            tmp_path, monkeypatch, stage2_migrated_postgres_database, model
        )
        try:
            running = asyncio.create_task(session.run_turn(PromptContent.text("Start")))
            await asyncio.wait_for(model.started.wait(), 10)
            turn = session.active_root_turn_id()
            assert turn is not None and starts == [turn]
            with pytest.raises(RuntimeError):
                await session.run_turn(PromptContent.text("Rejected"))
            assert session.active_root_turn_id() == turn and starts == [turn]
            steer = await session.steer_active_turn(
                command_id=random_id("command"),
                content=PromptContent.text("Continue here"),
                target_turn_id=turn,
            )
            assert steer.status == "PENDING"
            model.release.set()
            assert (await running).turn_id == turn
            assert [request.turn_id for request in model.requests] == [turn, turn]
            assert starts == [turn]

            task = await create(core.scheduled_tasks, session, once=True)
            command = random_id("command")
            await core.scheduled_tasks.run_now(
                {
                    "client_command_id": command,
                    "session_id": session.session_id,
                    "task_id": task["id"],
                    "expected_revision": task["revision"],
                    "request_at_utc": datetime.now(timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                }
            )

            async def completed():
                result = await session.query_command(command)
                return (
                    result.prompt_delivery.execution.status
                    is RequestExecutionStatus.COMPLETED
                )

            await settled(completed)
            assert len(model.requests) == 3 and starts == [turn]
        finally:
            model.release.set()
            await core.shutdown()

    asyncio.run(scenario())


def test_queued_user_message_starts_once_across_plan_continuation_and_retry(
    tmp_path, monkeypatch, stage2_migrated_postgres_database
):
    async def scenario():
        model = _EnterPlanThenTextModel()
        core, session, starts = await _observe_starts(
            tmp_path, monkeypatch, stage2_migrated_postgres_database, model
        )
        try:
            command = random_id("command")
            prompt = PromptContent.text("Make a plan")
            await session.submit_prompt(command_id=command, content=prompt)
            await asyncio.wait_for(model.completed.wait(), 10)
            if session._active_task is not None:
                await session._active_task
            await session.submit_prompt(command_id=command, content=prompt)
            initial, successor = model.requests
            assert initial.turn_id != successor.turn_id
            assert starts == [initial.turn_id]
        finally:
            await core.shutdown()

    asyncio.run(scenario())
