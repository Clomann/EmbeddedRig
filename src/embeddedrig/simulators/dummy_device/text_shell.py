"""Line-based shells on a pty: the base for the console and the text-command test API.

The test API (second UART) answers one command per line and ends every reply with the prompt
``"> "``. No echo. Commands: ``version`` (``fw=X hw=N``), ``status`` (``key=value`` pairs),
``mode <idle|measure|sleep>`` (``OK``). Errors are ``ERR <code> <text>``. In ``measure`` mode
it sends ``EVT meas t=<temp> h=<hum>`` lines on its own every ``event_interval`` seconds.
"""

from __future__ import annotations

import threading

from embeddedrig.simulators.dummy_device.device import HW_REVISION, SENSORS, DummyDevice
from embeddedrig.simulators.dummy_device.pty_port import PtyPort

PROMPT = "> "


class LineShell:
    """Assembles input lines and hands complete ones to ``handle`` while the app runs."""

    def __init__(self, port: PtyPort | None = None) -> None:
        self.port = port or PtyPort(self._on_input)
        self.device: DummyDevice | None = None
        self._line = b""

    def write(self, text: str) -> None:
        self.port.write(text.encode())

    def _on_input(self, data: bytes) -> None:
        for byte in data:
            ch = bytes([byte])
            if ch in (b"\r", b"\n"):
                line, self._line = self._line, b""
                if line or ch == b"\r":
                    dev = self.device
                    if dev is not None and dev.running:  # nothing listens while not running
                        self.handle(dev, line.decode(errors="replace").strip())
            else:
                self._line += ch

    def handle(self, dev: DummyDevice, line: str) -> None:
        raise NotImplementedError


class TestApiShell(LineShell):
    def __init__(self, port: PtyPort | None = None, event_interval: float = 0.2) -> None:
        super().__init__(port)
        self.event_interval = event_interval
        self._stop = threading.Event()
        self._ticker = threading.Thread(target=self._tick, daemon=True, name="test-api events")

    def start(self) -> None:
        self.port.start()
        self._ticker.start()

    def close(self) -> None:
        self._stop.set()
        self.port.close()

    def handle(self, dev: DummyDevice, line: str) -> None:
        words = line.split()
        if not words:
            self.write(PROMPT)
            return
        cmd, args = words[0], words[1:]
        if cmd == "version":
            reply = f"fw={dev.image.version if dev.image else '?'} hw={HW_REVISION}"
        elif cmd == "status":
            reply = " ".join(f"{k}={v}" for k, v in dev.status().items())
        elif cmd == "mode":
            try:
                dev.set_mode(args[0] if args else "")
                reply = "OK"
            except ValueError as exc:
                reply = f"ERR 2 {exc}"
        else:
            reply = f"ERR 1 unknown command '{cmd}'"
        self.write(reply + "\r\n" + PROMPT)

    def _tick(self) -> None:
        while not self._stop.wait(self.event_interval):
            dev = self.device
            if dev is not None and dev.running and dev.mode == "measure":
                self.write(f"EVT meas t={SENSORS['temp_c']} h={SENSORS['hum_pct']}\r\n")
