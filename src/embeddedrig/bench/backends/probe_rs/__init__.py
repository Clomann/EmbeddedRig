"""probe-rs backend: flash, erase, verify and reset through the ``probe-rs`` command line.

Profile parameters::

    flash:
      driver: probe-rs
      resource: probe            # bench resource; its 'selector' (VID:PID[:SERIAL]) picks the probe
      chip: STM32H743ZITx        # default: the board's mcu.part
      protocol: swd              # optional
      speed: 4000                # optional, kHz
      base_address: 0x08000000   # for .bin images; default: the board's memory.flash.base
      # or, for several cores: slots: { cm7: { base_address: ..., image: ... }, cm4: { ... } }
      commands: { ... }          # optional overrides, see bench/backends/cli_tool.py
    reset: { via: flash }

``probe-rs reset`` has no reset-and-halt, so ``reset(kind="halt")`` needs a
``commands.reset_halt`` override; ``soft`` runs the same reset as ``hard``.
"""

from __future__ import annotations

from typing import Any, ClassVar

from embeddedrig.bench.backends.cli_tool import CliToolBackend, Template

_TARGET = ["--chip", "{chip}", ["--probe", "{selector}"], ["--protocol", "{protocol}"], ["--speed", "{speed}"]]
_IMAGE = ["--binary-format", "{binary_format}", ["--base-address", "{base_address}"], "{image}"]


class ProbeRsBackend(CliToolBackend):
    EXE = "probe-rs"
    PRIORITY = 10
    REQUIRED = ("chip",)
    COMMANDS: ClassVar[dict[str, Template]] = {
        "flash": ["{exe}", "download", *_TARGET, ["{verify_flag}"], *_IMAGE],
        "verify": ["{exe}", "verify", *_TARGET, *_IMAGE],
        "erase": ["{exe}", "erase", *_TARGET],
        "reset_hard": ["{exe}", "reset", *_TARGET],
        "reset_soft": ["{exe}", "reset", *_TARGET],
    }

    def verify_vars(self, verify: bool) -> dict[str, Any]:
        return {"verify_flag": "--verify" if verify else None}
