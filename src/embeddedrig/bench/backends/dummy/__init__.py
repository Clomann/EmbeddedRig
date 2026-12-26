"""Dummy backend: stand-in for a probe and instruments, so every tool runs without hardware.

With ``port`` in its resource, flash, erase, reset and halt go to the dummy device simulator's
probe port (JSON lines over TCP), so flashing changes the firmware the simulator runs, and
the logic analyzer records the simulator's signals. Without it, everything stays in memory and
the analyzer sees a 1 kHz, 50 % square wave. Debug memory and the scope are always in memory;
a debug session (``attach``) is a stand-in on the same state, with no fault.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import tempfile
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.debug import (
    CoreStatus,
    Debugger,
    DebugSession,
    FaultEvidence,
    GdbServer,
    ToolResult,
)
from embeddedrig.bench.capabilities.flash import Flasher, FlashReport
from embeddedrig.bench.capabilities.logic import Capture, LogicAnalyzer, Trigger
from embeddedrig.bench.capabilities.reset import ResetKind, Resetter
from embeddedrig.bench.capabilities.scope import Oscilloscope
from embeddedrig.core.errors import EmbeddedRigError, NotSupported, ResourceUnavailable
from embeddedrig.core.host import HostContext

# 1x1 transparent PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

_SCOPE_VALUES = {"frequency": 1000.0, "duty": 50.0, "vpp": 3.3, "vrms": 1.65, "rise_time": 5e-9}


def _square_waves_csv(
    channels: list[int], waves: dict[int, tuple[float, float]], start: float, duration: float, rising_at_0: bool
) -> str:
    """CSV (time_s, ch...) with a row at every change of a square wave per channel.

    ``waves`` maps a channel to (frequency, duty); frequency 0 holds the level (high if
    duty >= 0.5). Each wave starts a period at 0, or its low phase there if not ``rising_at_0``.
    """

    def level(c: int, t: float) -> int:
        freq, duty = waves[c]
        if freq <= 0:
            return int(duty >= 0.5)
        phase = (t * freq) % 1.0
        if not rising_at_0:
            phase = (phase + duty) % 1.0
        return int(phase < duty - 1e-9)

    times = {start, 0.0} if start < 0 else {start}
    for c in channels:
        freq, duty = waves[c]
        if freq <= 0:
            continue
        period = 1.0 / freq
        k = int(start * freq) - 1
        while k * period <= start + duration:
            for edge in (0.0, duty if rising_at_0 else 1.0 - duty):
                t = k * period + edge * period
                if start <= t <= start + duration:
                    times.add(round(t, 12))
            k += 1
    lines = ["time_s," + ",".join(f"ch{c}" for c in channels)]
    last = None
    for t in sorted(times):
        levels = tuple(level(c, t + 1e-12) for c in channels)
        if levels != last:
            lines.append(f"{t:.9f}," + ",".join(map(str, levels)))
            last = levels
    return "\n".join(lines) + "\n"


def _wave(signal: dict[str, Any] | None) -> tuple[float, float]:
    if not signal:
        return (0.0, 0.0)
    return (float(signal.get("frequency_hz", 0.0)), float(signal.get("duty", 0.0)))


def _probe_address(config: dict[str, Any]) -> tuple[str, int] | None:
    res = config.get("resource") or {}
    if res.get("port") in (None, ""):
        return None
    return str(res.get("host") or "127.0.0.1"), int(res["port"])


class DummyBackend(Backend, Flasher, Resetter, Debugger, LogicAnalyzer, Oscilloscope):
    PROVIDES = frozenset({"flash", "reset", "debug", "logic", "scope"})
    PRIORITY = 1000  # last resort for driver: auto

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.address = _probe_address(config)
        self.image_sha256: str | None = None
        self.reset_count = 0
        self.halted = False
        self.memory: dict[int, int] = {}

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        address = _probe_address(config)
        if address is None:
            return None
        try:
            with socket.create_connection(address, timeout=0.3):
                return None
        except OSError:
            return f"dummy device simulator not reachable at {address[0]}:{address[1]} (run embeddedrig-dummy-device)"

    def _probe(self, cmd: str, **args: Any) -> dict[str, Any]:
        """Send one request to the simulator's probe port; no-op in memory-only mode."""
        if self.address is None:
            return {}
        try:
            with socket.create_connection(self.address, timeout=5) as sock:
                sock.sendall(json.dumps({"cmd": cmd, **args}).encode() + b"\n")
                reply = json.loads(sock.makefile().readline() or "{}")
        except (OSError, ValueError) as exc:
            host, port = self.address
            raise ResourceUnavailable(
                f"dummy device simulator not reachable at {host}:{port}: {exc}", hint="run embeddedrig-dummy-device"
            ) from exc
        if not reply.get("ok"):
            raise EmbeddedRigError(f"dummy probe: {reply.get('error', 'no reply')}")
        return reply

    # Flasher
    def flash(
        self, image: Path, *, erase: bool = False, verify: bool = True, base_address: int | None = None
    ) -> FlashReport:
        start = time.monotonic()
        data = Path(image).read_bytes()
        if erase:
            self.erase()
        self.image_sha256 = hashlib.sha256(data).hexdigest()
        reply = self._probe("flash", data=base64.b64encode(data).decode())
        verified = verify and reply.get("flash_sha256", self.image_sha256) == self.image_sha256
        self.reset("hard")
        return FlashReport(Path(image), len(data), verified, time.monotonic() - start, running=True)

    def erase(self) -> None:
        self._probe("erase")
        self.image_sha256 = None

    def matches(self, image: Path, *, base_address: int | None = None) -> bool | None:
        current = self._probe("info").get("flash_sha256") if self.address else self.image_sha256
        return current == hashlib.sha256(Path(image).read_bytes()).hexdigest()

    # Resetter
    def reset(self, kind: ResetKind = "hard") -> None:
        self._probe("reset", kind=kind)
        self.reset_count += 1
        self.halted = kind == "halt"

    # Debugger
    def halt(self) -> None:
        self._probe("halt")
        self.halted = True

    def resume(self) -> None:
        self._probe("resume")
        self.halted = False

    def read_memory(self, address: int, size: int) -> bytes:
        return bytes(self.memory.get(address + i, 0) for i in range(size))

    def write_memory(self, address: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.memory[address + i] = b

    def read_registers(self) -> dict[str, int]:
        return {"pc": 0x08000100, "sp": 0x20001000, "lr": 0xFFFFFFFF, "xpsr": 0x01000000}

    def attach(self, server: GdbServer, workdir: Path, *, allowed: Collection[str] = ()) -> DebugSession:
        self.halt()
        return _DummySession(self)

    # LogicAnalyzer
    def capture(
        self,
        channels: list[int],
        duration_s: float,
        sample_rate_hz: int | None = None,
        trigger: Trigger | None = None,
    ) -> Capture:
        """Square waves as CSV rows at each change: the simulator's signals (channels it does
        not drive stay low), or 1 kHz, 50 % on every channel in memory.

        With a trigger, the waves have an edge of that kind at 0."""
        rate = sample_rate_hz or 10_000_000
        start = 0.0 - (trigger or {}).get("pre_s", 0.0)
        rising_first = (trigger or {}).get("edge", "rising") == "rising"
        if self.address is None:
            waves = {c: (1000.0, 0.5) for c in channels}
        else:
            driven = self._probe("signals").get("channels", {})
            waves = {c: _wave(driven.get(str(c))) for c in channels}
        out_dir = Path(tempfile.gettempdir()) / "embeddedrig-dummy"
        out_dir.mkdir(exist_ok=True)
        path = out_dir / f"capture-{time.time_ns()}.csv"
        path.write_text(_square_waves_csv(channels, waves, start, duration_s, rising_first))
        return Capture(path, tuple(channels), rate, duration_s - start, start)

    # Oscilloscope
    def measure(self, channel: int, quantity: str) -> float:
        if quantity not in _SCOPE_VALUES:
            raise NotSupported(f"dummy scope cannot measure '{quantity}'", available=sorted(_SCOPE_VALUES))
        return _SCOPE_VALUES[quantity]

    def screenshot(self) -> bytes:
        return _PNG


class _DummySession(DebugSession):
    """The dummy backend's debugger state as a session: halted until closed or resumed."""

    def __init__(self, backend: DummyBackend) -> None:
        self.backend = backend

    def status(self) -> CoreStatus:
        if not self.backend.halted:
            return CoreStatus("running")
        regs = self.backend.read_registers()
        return CoreStatus("halted", regs["pc"], regs["sp"], regs["lr"])

    def halt(self) -> None:
        self.backend.halt()

    def resume(self) -> None:
        self.backend.resume()

    def step(self) -> None:
        raise NotSupported("the dummy debugger doesn't step")

    def set_breakpoint(self, address: int) -> None:
        raise NotSupported("the dummy debugger has no breakpoints")

    def clear_breakpoint(self, address: int) -> None:
        raise NotSupported("the dummy debugger has no breakpoints")

    def registers(self) -> dict[str, int]:
        return self.backend.read_registers()

    def read_memory(self, address: int, size: int) -> bytes:
        return self.backend.read_memory(address, size)

    def fault(self) -> FaultEvidence:
        return FaultEvidence({"cfsr": 0, "hfsr": 0, **self.backend.read_registers()})

    def tool_safety(self, tool: str) -> str | None:
        raise NotSupported("the dummy debugger has no tools of its own")

    def call(self, tool: str, args: dict[str, Any]) -> ToolResult:
        raise NotSupported("the dummy debugger has no tools of its own")

    def close(self) -> None:
        self.backend.resume()
