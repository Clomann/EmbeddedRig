"""The simulated device: flash contents, boot sequence and run state.

Output goes to a ``write`` callback (the console UART). Booting runs on a thread with short
delays, like a real boot log; a new reset cancels a boot in progress.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from typing import Any

from embeddedrig.simulators.dummy_device.image import ImageInfo, parse_image

BOOTLOADER = "dummy bootloader 0.1"
HW_REVISION = 1
MODES = ("idle", "measure", "sleep")
SENSORS = {"temp_c": 21, "hum_pct": 40}  # constant, so tests can compare interfaces
# PWM output (logic analyzer channel 0 on the dummy bench): its duty cycle shows the mode,
# so a test can see a mode change on the signal. Low while the application does not run.
PWM_HZ = 1000.0
PWM_DUTY = {"idle": 0.1, "measure": 0.5, "sleep": 0.0}


class DummyDevice:
    def __init__(self, write: Callable[[str], None], *, boot_delay: float = 0.02) -> None:
        self._write = write
        self.boot_delay = boot_delay
        self._lock = threading.RLock()
        self._generation = 0
        self.flash_data = b""
        self.state = "off"  # off | booting | running | bootloader | halted
        self.image: ImageInfo | None = None
        self.boot_error: str | None = None
        self.boots = 0
        self._booted_at = 0.0
        self.mode = "idle"  # application state, back to idle on every boot

    # -- probe operations ------------------------------------------------------------
    def flash(self, data: bytes) -> None:
        with self._lock:
            self._stop_cpu()
            self.flash_data = bytes(data)
            self.state = "halted"

    def erase(self) -> None:
        with self._lock:
            self._stop_cpu()
            self.flash_data = b""
            self.state = "halted"

    def reset(self, kind: str = "hard") -> None:
        if kind not in ("hard", "soft", "halt"):
            raise ValueError(f"unknown reset kind {kind!r}")
        with self._lock:
            self._stop_cpu()
            if kind == "halt":
                self.state = "halted"
                return
            self._start_boot()

    def halt(self) -> None:
        with self._lock:
            self._stop_cpu()
            self.state = "halted"

    def resume(self) -> None:
        with self._lock:
            if self.state == "halted":
                self._start_boot()

    def flash_sha256(self) -> str:
        return hashlib.sha256(self.flash_data).hexdigest()

    def info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "version": self.image.version if self.image else None,
                "boot_error": self.boot_error,
                "boots": self.boots,
                "uptime_s": round(self.uptime(), 3),
                "flash_sha256": self.flash_sha256(),
                "flash_bytes": len(self.flash_data),
            }

    # -- application (what the REST API and the test API expose) -----------------------
    @property
    def running(self) -> bool:
        return self.state == "running"

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"invalid mode '{mode}'")
        self.mode = mode

    def pwm(self) -> tuple[float, float]:
        """(frequency, duty cycle) of the PWM output; frequency 0 holds the level."""
        with self._lock:
            duty = PWM_DUTY[self.mode] if self.running else 0.0
            return (PWM_HZ if 0 < duty < 1 else 0.0, duty)

    def status(self) -> dict[str, Any]:
        return {"mode": self.mode, "uptime_s": int(self.uptime()), **SENSORS}

    def uptime(self) -> float:
        return time.monotonic() - self._booted_at if self.state == "running" else 0.0

    # -- boot ------------------------------------------------------------------------
    def _stop_cpu(self) -> None:
        self._generation += 1  # cancels a boot thread in progress

    def _start_boot(self) -> None:
        self._generation += 1
        self.state = "booting"
        self.boots += 1
        threading.Thread(target=self._boot, args=(self._generation,), daemon=True).start()

    def _boot(self, generation: int) -> None:
        def say(line: str) -> bool:
            time.sleep(self.boot_delay)
            with self._lock:
                if generation != self._generation:
                    return False
                self._write(line + "\r\n")
                return True

        if not say(f"\r\n[boot] {BOOTLOADER}"):
            return
        try:
            image = parse_image(self.flash_data)
        except ValueError as exc:
            with self._lock:
                if generation != self._generation:
                    return
                self.image, self.boot_error = None, str(exc)
            if say(f"[boot] no valid image: {exc}") and say("[boot] waiting in bootloader"):
                with self._lock:
                    if generation == self._generation:
                        self.state = "bootloader"
            return
        if not say(f"[boot] image ok: fw {image.version}, {image.size} bytes, crc32 {image.crc32:08x}"):
            return
        if not say(f"[app] starting dummy-device fw {image.version}"):
            return
        time.sleep(self.boot_delay)
        with self._lock:
            if generation == self._generation:
                self.image, self.boot_error = image, None
                self.mode = "idle"
                self.state = "running"
                self._booted_at = time.monotonic()
                # in one step with the state: a command sent right after "ready" is answered
                self._write(f"dummy-device ready (fw {image.version})\r\n> ")
