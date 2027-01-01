"""Private boundary to the user-controlled interactive desktop.

The host owns takeover, OS permission checks, device serialization, native
liveness, coordinate conversion and input release. The kernel owns ROOT Cell
admission, the public IDs and task context.
Desktop selection is a property of the trusted connection, never of the
Python process (which can for example run inside WSL).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pulsara_agent.code_mode.host import CodeModeHost


class ComputerHost(Protocol):
    def desktop_idle(self, session_id: str) -> None:
        """End this ROOT's activity indicator without relinquishing its selection."""
        ...

    def human_turn_started(self, session_id: str) -> None:
        """Notify the desktop of a new human ROOT turn without awaiting a reply."""
        ...

    def subscribe_stop(
        self, callback: Callable[[str | None, str], None]
    ) -> Callable[[], None]: ...

    async def request(
        self,
        *,
        session_id: str,
        cell_id: str,
        call_id: str,
        method: str,
        data: dict,
        cancel: asyncio.Event | None = None,
        budget: CodeModeHost | None = None,
    ) -> dict:
        """Settle even when cancelled. A dispatched operation must never be retried."""
        ...
