"""Console UART: boot log and a small interactive shell.

Commands (only while the app runs): ``help``, ``version``, ``status``, ``reboot``. Lines end
with ``\\r\\n``; the prompt is ``"> "``. Unknown commands answer ``ERR 1 ...``.
"""

from __future__ import annotations

from embeddedrig.simulators.dummy_device.device import HW_REVISION, DummyDevice
from embeddedrig.simulators.dummy_device.text_shell import LineShell

COMMANDS = ("help", "version", "status", "reboot")


class ConsoleShell(LineShell):
    def handle(self, dev: DummyDevice, line: str) -> None:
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
