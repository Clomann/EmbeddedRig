"""Lines that a command line tool drives, such as a relay board's or a microcontroller's.

Bench resource::

    pins: { type: gpio, backend: command,
            set: "pinctl {line} {level}", release: "pinctl {line} input", get: "pinctl {line}" }

``{line}`` is the line's name from the target's wiring, ``{level}`` is 1 or 0. One of ``set`` and ``get``
is enough. Without ``release`` a line keeps its last level, without ``get`` it can't be read. ``get``
prints ``1`` or ``0`` (or ``high``, ``low``) as its last line; anything else is an error, not a level. The tool has to leave the line as set when it exits.
``timeout`` (default 30 s) is per command.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Any

from embeddedrig.bench.capabilities.gpio import Gpio
from embeddedrig.core.errors import NotSupported, ToolFailed

GPIO_COMMANDS = ("set", "release", "get")
_LEVELS = {"1": True, "high": True, "0": False, "low": False}


class CommandGpio(Gpio):
    """``run(name, cmd)`` runs one command and returns its output, or raises if it failed."""

    def __init__(self, commands: dict[str, Any], run: Callable[[str, Any], str]) -> None:
        self.commands, self._run = commands, run
        self.driven: set[str] = set()

    def drive(self, line: str, high: bool) -> None:
        if self.commands["set"] is None:
            raise NotSupported("these lines can only be read: their bench resource has no 'set' command")
        self.driven.add(line)  # also if the command fails, as it may have driven it
        self._call("set", line, high)

    def release(self, line: str) -> bool:
        if self.commands["release"] is None:
            return False
        self._call("release", line)
        self.driven.discard(line)
        return True

    def read(self, line: str) -> bool | None:
        if self.commands["get"] is None:
            return None
        lines = self._call("get", line).strip().splitlines()
        word = lines[-1].strip().lower() if lines else ""
        if word not in _LEVELS:
            raise ToolFailed(f"gpio 'get' command for line {line} printed no level but '{word}'", output=word)
        return _LEVELS[word]

    def close(self) -> None:
        """Release what is still driven; the first failure is raised once all were tried."""
        failed: Exception | None = None
        for line in sorted(self.driven):
            try:
                self.release(line)
            except Exception as exc:  # noqa: BLE001 - the other lines still have to go
                failed = failed or exc
        self.driven.clear()
        if failed:
            raise failed

    def _call(self, name: str, line: str, high: bool = False) -> str:
        values = {"{line}": line, "{level}": str(int(high))}

        def fill(text: str, quote: bool) -> str:
            for key, value in values.items():
                text = text.replace(key, shlex.quote(value) if quote else value)
            return text

        cmd = self.commands[name]
        filled = [fill(str(a), False) for a in cmd] if isinstance(cmd, list) else fill(str(cmd), True)
        return self._run(name, filled)
