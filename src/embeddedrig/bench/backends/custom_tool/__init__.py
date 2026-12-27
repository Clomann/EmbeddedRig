"""Flash and reset with any command line tool, described in the profile alone.

For a board whose flashing tool has no backend of its own, such as a UART bootloader's::

    flash:
      driver: cli-tool
      resource: uart               # its parameters are variables; {path}: the serial port
      exe: esptool                 # on PATH, or a path
      base_address: 0              # for .bin images; default: the board's memory.flash.base
      verifies: true               # the flash command checks what it wrote (default: false)
      commands:
        flash:      ["{exe}", "--port", "{path}", "write-flash", "{base_address}", "{image}"]
        reset_hard: ["{exe}", "--port", "{path}", "--after", "hard-reset", "run"]
    reset: { via: flash }

``commands`` are the templates of ``bench/backends/cli_tool.py``, which lists the operations and
variables. ``reset_hard`` also runs after each flash. Without a ``verify`` command
``flash.ensure_image`` always flashes.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from embeddedrig.bench.backends.cli_tool import CliToolBackend
from embeddedrig.bench.capabilities.flash import FlashReport
from embeddedrig.core.host import HostContext, find_serial_port


class CustomToolBackend(CliToolBackend):
    RESOURCE_TYPES = None

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.EXE = Path(self.exe).name  # names the tool in errors

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        for key in ("exe", "commands"):
            if not config.get(key):
                return f"missing parameter '{key}'"
        resource = config.get("resource") or {}
        reason = find_serial_port(resource)[1] if resource.get("type") == "serial_port" else None
        return reason or super().check_available(ctx, config)

    @classmethod
    def _variables(cls, config: dict[str, Any]) -> dict[str, Any]:
        variables = super()._variables(config)
        resource = config.get("resource") or {}
        if resource.get("type") == "serial_port":  # also one found by its USB 'match'
            variables["path"] = find_serial_port(resource)[0]
        return variables

    def flash(
        self, image: Path, *, erase: bool = False, verify: bool = True, base_address: int | None = None
    ) -> FlashReport:
        report = super().flash(image, erase=erase, verify=verify, base_address=base_address)
        return replace(report, verified=bool(self.config.get("verifies")))
