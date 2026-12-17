"""OpenOCD backend: flash, erase, verify and reset with one ``openocd`` run per operation.

Profile parameters::

    flash:
      driver: openocd
      resource: probe                    # its 'serial' selects the adapter, if given
      interface_cfg: interface/stlink.cfg
      target_cfg: target/stm32h7x.cfg    # required
      speed: 4000                        # optional, kHz
      base_address: 0x08000000           # for .bin images; default: board memory.flash.base
      commands: { ... }                  # optional overrides, see bench/backends/cli_tool.py
    reset: { via: flash }

Reset kinds map to ``reset run`` (hard, soft) and ``reset halt``. Every command ends with
``shutdown``, so OpenOCD never stays running as a server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from embedmcp.bench.backends.cli_tool import CliToolBackend, Template

_SETUP = [
    "{exe}",
    "-f", "{interface_cfg}",
    ["-c", "adapter serial {serial}"],
    "-f", "{target_cfg}",
    ["-c", "adapter speed {speed}"],
]


def _session(*commands: str) -> list[Any]:
    return [*_SETUP, *[part for c in commands for part in ("-c", c)]]


class OpenOcdBackend(CliToolBackend):
    EXE = "openocd"
    PRIORITY = 20
    REQUIRED = ("interface_cfg", "target_cfg")
    COMMANDS: ClassVar[dict[str, Template]] = {
        "flash": _session("program {image_tcl} {address} {verify_word} exit"),
        "verify": _session("init", "reset halt", "verify_image {image_tcl} {address}", "reset run", "shutdown"),
        "erase": _session("init", "reset halt", "flash erase_sector 0 0 last", "shutdown"),
        "reset_hard": _session("init", "reset run", "shutdown"),
        "reset_soft": _session("init", "reset run", "shutdown"),
        "reset_halt": _session("init", "reset halt", "shutdown"),
    }

    @classmethod
    def _variables(cls, config: dict[str, Any]) -> dict[str, Any]:
        variables = super()._variables(config)
        variables.setdefault("interface_cfg", "interface/stlink.cfg")
        return variables

    def image_vars(self, image: Path) -> dict[str, Any]:
        out = super().image_vars(image)
        out["address"] = out["base_address"] or ""  # OpenOCD adds an address to ELF/hex too
        return out

    def verify_vars(self, verify: bool) -> dict[str, Any]:
        return {"verify_word": "verify" if verify else ""}
