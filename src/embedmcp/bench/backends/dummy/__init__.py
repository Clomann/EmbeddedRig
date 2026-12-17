"""Dummy backend: deterministic in-memory stand-in for a probe and instruments.

It lets every tool run without hardware. From M1 on it is wired to the dummy device
simulator (flashing sets the simulated firmware version, reset restarts it).
"""

from __future__ import annotations

import base64
import hashlib
import tempfile
import time
from pathlib import Path
from typing import Any

from embedmcp.bench.backends.base import Backend
from embedmcp.bench.capabilities.debug import Debugger
from embedmcp.bench.capabilities.flash import Flasher, FlashReport
from embedmcp.bench.capabilities.logic import Capture, LogicAnalyzer
from embedmcp.bench.capabilities.reset import ResetKind, Resetter
from embedmcp.bench.capabilities.scope import Oscilloscope
from embedmcp.core.errors import NotSupported
from embedmcp.core.host import HostContext

# 1x1 transparent PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

_SCOPE_VALUES = {"frequency": 1000.0, "duty": 50.0, "vpp": 3.3, "vrms": 1.65, "rise_time": 5e-9}


class DummyBackend(Backend, Flasher, Resetter, Debugger, LogicAnalyzer, Oscilloscope):
    PROVIDES = frozenset({"flash", "reset", "debug", "logic", "scope"})
    PRIORITY = 1000  # last resort for driver: auto

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.image_sha256: str | None = None
        self.reset_count = 0
        self.halted = False
        self.memory: dict[int, int] = {}

    # Flasher
    def flash(self, image: Path, *, erase: bool = False, verify: bool = True) -> FlashReport:
        start = time.monotonic()
        data = Path(image).read_bytes()
        if erase:
            self.erase()
        self.image_sha256 = hashlib.sha256(data).hexdigest()
        return FlashReport(Path(image), len(data), verify, time.monotonic() - start)

    def erase(self) -> None:
        self.image_sha256 = None

    # Resetter
    def reset(self, kind: ResetKind = "hard") -> None:
        self.reset_count += 1
        self.halted = kind == "halt"

    # Debugger
    def halt(self) -> None:
        self.halted = True

    def resume(self) -> None:
        self.halted = False

    def read_memory(self, address: int, size: int) -> bytes:
        return bytes(self.memory.get(address + i, 0) for i in range(size))

    def write_memory(self, address: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.memory[address + i] = b

    def read_registers(self) -> dict[str, int]:
        return {"pc": 0x08000100, "sp": 0x20001000, "lr": 0xFFFFFFFF, "xpsr": 0x01000000}

    # LogicAnalyzer
    def capture(
        self,
        channels: list[int],
        duration_s: float,
        sample_rate_hz: int | None = None,
        trigger: dict | None = None,
    ) -> Capture:
        """Write a 1 kHz, 50 % square wave on every channel as CSV (time_s, ch...)."""
        rate = sample_rate_hz or 10_000
        n = max(1, int(duration_s * rate))
        out_dir = Path(tempfile.gettempdir()) / "embedmcp-dummy"
        out_dir.mkdir(exist_ok=True)
        path = out_dir / f"capture-{time.time_ns()}.csv"
        lines = ["time_s," + ",".join(f"ch{c}" for c in channels)]
        for i in range(n):
            level = int((i * 1000 // rate) % 2 == 0) if rate >= 2000 else 1
            lines.append(f"{i / rate:.6f}," + ",".join(str(level) for _ in channels))
        path.write_text("\n".join(lines) + "\n")
        return Capture(path, tuple(channels), rate, duration_s)

    # Oscilloscope
    def measure(self, channel: int, quantity: str) -> float:
        if quantity not in _SCOPE_VALUES:
            raise NotSupported(f"dummy scope cannot measure '{quantity}'", available=sorted(_SCOPE_VALUES))
        return _SCOPE_VALUES[quantity]

    def screenshot(self) -> bytes:
        return _PNG
