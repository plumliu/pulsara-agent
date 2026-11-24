"""Archive eligibility reflects live work throughout a session tree."""

import asyncio
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pulsara_agent.conversation_kernel import host_management
from pulsara_agent.conversation_kernel.host import KernelHostCore
from pulsara_agent.identity import random_id
from tests.support.model_config import test_model_runtime as model_runtime


@pytest.mark.parametrize("present_before", [True, False])
def test_archive_projection_checks_children_entering_or_leaving_during_the_read(monkeypatch, present_before):
    async def run():
        root_id, child_id = random_id("session"), random_id("session")
        root = SimpleNamespace(session_id=root_id, root_session_id=None,
                               inspect_archive_idle=AsyncMock(return_value=True))
        child = SimpleNamespace(session_id=child_id, root_session_id=root_id,
                                inspect_archive_idle=AsyncMock(return_value=False))
        root_host, child_host = random_id("host"), random_id("host")
        core = KernelHostCore(model_runtime=model_runtime())
        core._sessions = {root_host: root}
        if present_before:
            core._sessions[child_host] = child
        core._ensure_resources = AsyncMock(return_value=object())

        reading = asyncio.Event()
        finish = Event()
        loop = asyncio.get_running_loop()
        local_ids = []

        def rows(_repository, _domain, _lifecycle, _deadline, _session_id, local_session_ids):
            local_ids.append(local_session_ids)
            loop.call_soon_threadsafe(reading.set)
            assert finish.wait(5)
            return [{
                "id": root_id, "title": None, "workspace_id": random_id("workspace"),
                "workspace_kind": "project", "workspace_root": "/test", "workspace_label": "test",
                "memory_domain_id": "u_local", "lifecycle": "OPEN", "writer_generation": 1,
                "latest_entry_sequence": 0, "updated_at": datetime.now(timezone.utc),
                "model_call_binding": None, "latest_root_turn": None, "subagent_count": 1,
                "archive_idle": True,
            }]

        monkeypatch.setattr(host_management, "_list_resumable_session_rows_across_workspaces", rows)
        read = asyncio.create_task(core.list_resumable_sessions_across_workspaces())
        try:
            await asyncio.wait_for(reading.wait(), 5)
            if present_before:
                core._sessions.pop(child_host)
            else:
                core._sessions[child_host] = child
        finally:
            finish.set()

        [summary] = await read
        assert not summary.archive_idle
        assert local_ids[0] == ((root_id, child_id) if present_before else (root_id,))
        child.inspect_archive_idle.assert_awaited_once()
        child.inspect_archive_idle.return_value = True
        [summary] = await core.list_resumable_sessions_across_workspaces()
        assert summary.archive_idle

    asyncio.run(run())
