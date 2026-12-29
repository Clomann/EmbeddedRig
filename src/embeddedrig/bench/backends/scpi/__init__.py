"""SCPI backend: an output of a bench supply as the target's outlet, over the network.

Bench resource::

    dut-power: { type: power_switch, backend: scpi, host: 192.0.2.8, port: 5025,
                 voltage: 3.3, current: 0.5, select: "INST:NSEL 1" }

``voltage`` and ``current`` (the limit) are sent before each switching on, so the target never gets what
somebody set at the front panel. Both are optional; only the profile can set them. ``select`` is sent
first on each connection, for a supply with several outputs; if two targets use outputs of the same supply at
the same time, name the output in each of the ``commands`` instead. ``commands`` replaces single commands of
a supply that spells them differently, as its manual says::

    commands: { on: ":OUTP CH1,ON", off: ":OUTP CH1,OFF", state: ":OUTP? CH1", volts: ":MEAS:VOLT? CH1",
                amps: ":MEAS:CURR? CH1", voltage: ":SOUR1:VOLT {value}", current: ":SOUR1:CURR {value}" }

After switching, ``error`` (``SYST:ERR?``) is asked, so a refused command fails the operation; ``error: null``
for a supply without it. ``port`` defaults to 5025, ``timeout`` to 5 s per answer. Each operation has a
connection of its own, as many instruments take only one.
"""

from __future__ import annotations

import contextlib
import socket
from collections.abc import Iterator
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.core.errors import ConfigError, OperationTimeout, ResourceUnavailable, ToolFailed
from embeddedrig.core.host import HostContext

COMMANDS: dict[str, str | None] = {
    "on": "OUTP ON", "off": "OUTP OFF", "state": "OUTP?", "voltage": "VOLT {value}", "current": "CURR {value}",
    "volts": "MEAS:VOLT?", "amps": "MEAS:CURR?", "error": "SYST:ERR?",
}


def _problem(params: dict[str, Any]) -> str | None:
    if not params.get("host"):
        return "needs 'host'"
    if unknown := sorted(set(params) - ScpiBackend.RESOURCE_SETTINGS - {"type", "backend", "power"}):
        # not only a warning: with a mistyped voltage the one from the front panel would go to the board
        return f"doesn't know '{unknown[0]}' (known: {', '.join(sorted(ScpiBackend.RESOURCE_SETTINGS))})"
    if unknown := sorted(set(params.get("commands") or {}) - set(COMMANDS)):
        return f"has no command '{unknown[0]}' to replace (known: {', '.join(COMMANDS)})"
    for key in ("voltage", "current"):
        try:
            if params.get(key) is not None and float(params[key]) < 0:
                return f"'{key}' must not be negative"
        except (TypeError, ValueError):
            return f"'{key}' must be a number, got {params[key]!r}"
    return None


class ScpiBackend(Backend, PowerSwitch):
    PROVIDES = frozenset({"power"})
    RESOURCE_TYPES = frozenset({"power_switch"})
    SETTINGS = frozenset()
    RESOURCE_SETTINGS = frozenset({"host", "port", "timeout", "voltage", "current", "select", "commands"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.params = dict(config.get("resource") or {})
        if reason := _problem(self.params):
            raise ConfigError(f"scpi backend {reason}")
        self.address = (str(self.params["host"]), int(self.params.get("port") or 5025))
        self.timeout = float(self.params.get("timeout", 5))
        self.commands = {**COMMANDS, **(self.params.get("commands") or {})}

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return _problem(config.get("resource") or {})

    @classmethod
    def check_present(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        """Whether an instrument answers; switches nothing."""
        if reason := cls.check_available(ctx, config):
            return reason
        backend = cls(config, ctx)
        try:
            with backend._connected(select=False) as link:
                link.ask("*IDN?")
        except (ResourceUnavailable, OperationTimeout) as exc:
            return str(exc)
        return None

    def set(self, on: bool) -> None:
        with self._connected() as link:
            for key in ("voltage", "current") if on else ():
                if self.params.get(key) is not None:
                    link.send(str(self.commands[key]).replace("{value}", f"{float(self.params[key]):g}"))
                    self._check(link)  # before the output goes on with a wrong voltage
            link.send(str(self.commands["on" if on else "off"]))
            self._check(link)

    def state(self) -> bool | None:
        if self.commands["state"] is None:
            return None
        with self._connected() as link:
            answer = link.ask(str(self.commands["state"])).upper()
        return answer in ("1", "ON", "+1")

    def measure(self) -> tuple[float, float]:
        with self._connected() as link:
            volts, amps = (link.number(str(self.commands[key])) for key in ("volts", "amps"))
        return volts, amps

    def _check(self, link: _Link) -> None:
        if self.commands["error"] is None:
            return
        answer = link.ask(str(self.commands["error"]))
        if answer.split(",")[0].strip() not in ("0", "+0"):
            raise ToolFailed(f"the supply at {link.name} refused '{link.last}': {answer}", command=link.last)

    @contextlib.contextmanager
    def _connected(self, select: bool = True) -> Iterator[_Link]:
        name = f"{self.address[0]}:{self.address[1]}"
        try:
            sock = socket.create_connection(self.address, timeout=self.timeout)
        except OSError as exc:
            raise ResourceUnavailable(f"no instrument at {name}: {exc.strerror or exc}") from exc
        with sock:
            link = _Link(sock, name)
            if select and self.params.get("select"):
                link.send(str(self.params["select"]))
            yield link


class _Link:
    """Lines to and from the instrument. ``last``: the last command that wasn't a question."""

    def __init__(self, sock: socket.socket, name: str) -> None:
        self.sock, self.name, self.last = sock, name, ""
        self.reader = sock.makefile("rb")

    def send(self, command: str) -> None:
        self.last = command
        self._write(command)

    def ask(self, question: str) -> str:
        self._write(question)
        try:
            answer = self.reader.readline()
        except TimeoutError as exc:
            raise OperationTimeout(f"{self.name} didn't answer '{question}'", command=question) from exc
        except OSError as exc:
            raise ResourceUnavailable(f"lost the instrument at {self.name}: {exc}") from exc
        if not answer:
            raise ResourceUnavailable(f"{self.name} closed the connection at '{question}'")
        return answer.decode(errors="replace").strip()

    def number(self, question: str) -> float:
        answer = self.ask(question)
        try:
            return float(answer.rstrip("VAva "))
        except ValueError as exc:
            raise ToolFailed(f"{self.name} answered '{question}' with '{answer}', not a number") from exc

    def _write(self, line: str) -> None:
        try:
            self.sock.sendall(line.encode() + b"\n")
        except OSError as exc:
            raise ResourceUnavailable(f"lost the instrument at {self.name}: {exc}") from exc
