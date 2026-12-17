"""Console UART: boot log and a small interactive shell.

Commands (only while the app runs): ``help``, ``version``, ``status``, ``reboot``. Lines end
with ``\\r\\n``; the prompt is ``"> "``. Unknown commands answer ``ERR 1 ...``.
"""

from __future__ import annotations

from embedmcp.simulators.dummy_device.device import HW_REVISION, DummyDevice
from embedmcp.simulators.dummy_device.pty_port import PtyPort

COMMANDS = ("help", "version", "status", "reboot")


class ConsoleShell:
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
                    self._handle(line.decode(errors="replace").strip())
            else:
                self._line += ch

    def _handle(self, line: str) -> None:
        dev = self.device
        if dev is None or dev.state != "running":
            return  # nothing listens while booting, halted or in the bootloader
        if not line:
            self.write("> ")
            return
        cmd = line.split()[0]
        if cmd == "help":
            self.write("commands: " + ", ".join(COMMANDS) + "\r\n> ")
        elif cmd == "version":
            self.write(f"fw={dev.image.version if dev.image else '?'} hw={HW_REVISION}\r\n> ")
        elif cmd == "status":
            self.write(f"state={dev.state} uptime={dev.uptime():.1f} boots={dev.boots}\r\n> ")
        elif cmd == "reboot":
            self.write("rebooting\r\n")
            dev.reset("soft")
        else:
            self.write(f"ERR 1 unknown command '{cmd}'\r\n> ")
