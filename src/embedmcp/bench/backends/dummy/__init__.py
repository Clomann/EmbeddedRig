"""Dummy backend: stand-in for a probe and instruments, so every tool runs without hardware.

With ``port`` in its resource, flash, erase, reset and halt go to the dummy device simulator's
probe port (JSON lines over TCP), so flashing changes the firmware the simulator boots.
Without it, everything stays in memory. Debug memory, the logic analyzer and the scope are
always in memory.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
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
from embedmcp.core.errors import EmbedMCPError, NotSupported, ResourceUnavailable
from embedmcp.core.host import HostContext

# 1x1 transparent PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

_SCOPE_VALUES = {"frequency": 1000.0, "duty": 50.0, "vpp": 3.3, "vrms": 1.65, "rise_time": 5e-9}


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
            return f"dummy device simulator not reachable at {address[0]}:{address[1]} (run embedmcp-dummy-device)"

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
                f"dummy device simulator not reachable at {host}:{port}: {exc}", hint="run embedmcp-dummy-device"
            ) from exc
        if not reply.get("ok"):
            raise EmbedMCPError(f"dummy probe: {reply.get('error', 'no reply')}")
        return reply

    # Flasher
    def flash(self, image: Path, *, erase: bool = False, verify: bool = True) -> FlashReport:
        start = time.monotonic()
        data = Path(image).read_bytes()
        if erase:
            self.erase()
        self.image_sha256 = hashlib.sha256(data).hexdigest()
        reply = self._probe("flash", data=base64.b64encode(data).decode())
        verified = verify and reply.get("flash_sha256", self.image_sha256) == self.image_sha256
        return FlashReport(Path(image), len(data), verified, time.monotonic() - start)

    def erase(self) -> None:
        self._probe("erase")
        self.image_sha256 = None

    def matches(self, image: Path) -> bool | None:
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
