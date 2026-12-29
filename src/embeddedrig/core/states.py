"""Steps of a target state, as written under ``states:`` in a target profile.

A step is ``"<capability>.<op>"`` or ``{"<capability>.<op>": args}``, for example::

    states:
      app:
        - build
        - flash.ensure_image          # flash only if the target holds a different image
        - reset.hard
        - console.expect: { pattern: 'ready', timeout: 5 }
        - device.wait: { op: get_status, via: rest, timeout: 20 }   # until REST answers too
        - gpio.set: { signal: BOOT0, level: low }
"""

from __future__ import annotations

from typing import Any

from embeddedrig.core.errors import ConfigError

STEPS = (
    "build",
    "flash",
    "flash.ensure_image",
    "reset.hard",
    "reset.soft",
    "reset.halt",
    "console.send",
    "console.expect",
    "device.wait",
    "gpio.set",
)


def parse_step(step: Any) -> tuple[str, Any]:
    """Return (step name, args); raise ``ConfigError`` for an unknown or malformed step."""
    if isinstance(step, str):
        name, args = step, None
    elif isinstance(step, dict) and len(step) == 1:
        name, args = next(iter(step.items()))
    else:
        raise ConfigError(f"malformed state step {step!r}", expected="'cap.op' or {'cap.op': args}")
    if name not in STEPS:
        raise ConfigError(f"unknown state step '{name}'", available=list(STEPS))
    return name, args
