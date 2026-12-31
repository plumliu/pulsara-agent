"""Disposable macOS fixture and Electron host for integration and model tests."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal

import psutil

from computer_use.fixture.run import build

if TYPE_CHECKING:
    from pulsara_agent.computer_use.transport import DesktopComputerHost

HERE = Path(__file__).resolve().parent
DESKTOP = HERE.parents[1] / "desktop"
ELECTRON = DESKTOP / "node_modules/electron/dist/Electron.app/Contents/MacOS/Electron"


def _state_line(fixture: subprocess.Popen) -> dict[str, Any]:
    # The fixture's private readback includes its complete event history.
    # It is independent of the small production control frames.
    assert fixture.stdout is not None
    line = fixture.stdout.readline()
    if not line:
        raise RuntimeError(f"Fixture closed its readback pipe ({fixture.poll()})")
    state = json.loads(line)
    if state["pid"] != fixture.pid:
        raise RuntimeError("Unexpected fixture PID")
    return state


class Rig:
    def __init__(self, fixture: subprocess.Popen, host: DesktopComputerHost):
        self._fixture = fixture
        self._lock = asyncio.Lock()
        self.computer_host = host
        self.events: list[dict[str, Any]] = []

    async def state(self, op: str = "state", *, card: str = "A") -> dict[str, Any]:
        """Read the AppKit process directly. Only tests inject window changes."""
        async with self._lock:
            assert self._fixture.stdin is not None
            self._fixture.stdin.write(
                json.dumps({"op": op, "card": card}).encode() + b"\n"
            )
            self._fixture.stdin.flush()
            return await asyncio.to_thread(_state_line, self._fixture)


@asynccontextmanager
async def fixture_host(
    *,
    windows: Literal["single", "same", "different"] = "single",
    visible: bool = False,
    secure: bool = False,
    reject_first_mouse: bool = False,
    native_probes: bool = False,
    lifecycle: bool = False,
    system_probe: bool = False,
) -> AsyncIterator[Rig]:
    """Start only our own signed target and a windowless Electron test main."""
    from pulsara_agent.computer_use.transport import DesktopComputerHost, encode_frame

    if sys.platform != "darwin":
        raise RuntimeError("AppKit tests require an interactive macOS desktop")
    if not ELECTRON.is_file():
        raise FileNotFoundError(
            "In desktop/, run node node_modules/electron/install.js"
        )
    if windows not in ("single", "same", "different"):
        raise ValueError("Unknown window layout")
    with TemporaryDirectory(prefix="pulsara-fixture-") as directory:
        root = Path(directory).resolve()
        executable = await asyncio.to_thread(build, root)
        command = [str(executable), "--pipe", "--windows", windows]
        if lifecycle:
            command.append("--lifecycle")
        if native_probes and system_probe:
            command.append("--system-probe")
        if visible:
            command.append("--visible")
        if secure:
            command.append("--secure")
        if reject_first_mouse:
            command.append("--reject-first-mouse")
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as fixture:
            await asyncio.to_thread(_state_line, fixture)
            if Path(psutil.Process(fixture.pid).exe()).resolve() != executable:
                raise RuntimeError("Fixture executable does not match the signed build")
            electron = await asyncio.create_subprocess_exec(
                ELECTRON,
                f"--user-data-dir={root / 'profile'}",
                HERE / "main.cjs",
                cwd=DESKTOP,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            reader, writer = electron.stdout, electron.stdin
            assert reader is not None and writer is not None

            def emit(frame: dict) -> None:
                if fixture.poll() is not None:
                    raise ConnectionError("Fixture exited")
                writer.write(encode_frame(frame))

            host = DesktopComputerHost(emit, drain=writer.drain)
            rig = Rig(fixture, host)

            async def receive() -> None:
                try:
                    async for line in reader:
                        frame = json.loads(line)
                        if frame["type"] == "rig-event":
                            rig.events.append(frame["event"])
                        else:
                            await host.accept(frame)
                finally:
                    host.close()
                    writer.close()

            pump = None
            try:
                emit(
                    {
                        "pid": fixture.pid,
                        "directory": str(root),
                        "nativeProbes": native_probes,
                        "lifecycle": lifecycle,
                        "systemProbe": system_probe,
                    }
                )
                await writer.drain()
                if await reader.readline() != b"ready\n":
                    raise RuntimeError(
                        "Electron fixture host failed to initialize. See stderr."
                    )
                pump = asyncio.create_task(receive())
                yield rig
            finally:
                host.close()
                writer.close()
                code = await electron.wait()
                if pump:
                    await pump
                if code:
                    raise RuntimeError(f"Electron fixture host exited with code {code}")
