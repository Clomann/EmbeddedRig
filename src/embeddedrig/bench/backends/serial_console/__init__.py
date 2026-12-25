"""Serial console backend (pyserial).

Profile parameters: the ``resource`` is a ``serial_port`` with ``path`` (a device or a URL
such as ``socket://host:port``) or a USB ``match`` (``vid``, ``pid``, ``serial``); ``baud``
(default 115200); ``buffer`` in characters (default 1 000 000). Devices are opened exclusively
on POSIX hosts.
"""

from __future__ import annotations

from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.backends.buffered_console import DEFAULT_BUFFER, BufferedConsole
from embeddedrig.core.errors import ResourceUnavailable
from embeddedrig.core.host import HostContext, find_serial_port, open_serial_port


class SerialConsoleBackend(BufferedConsole, Backend):
    PROVIDES = frozenset({"console"})
    RESOURCE_TYPES = frozenset({"serial_port"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        import serial

        path, reason = find_serial_port(config.get("resource") or {})
        if path is None:
            raise ResourceUnavailable(f"console port unavailable: {reason}")
        try:
            self._port = open_serial_port(path, int(config.get("baud", 115200)), timeout=0.05)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ResourceUnavailable(f"cannot open {path}: {exc}") from exc
        self._start(path, int(config.get("buffer", DEFAULT_BUFFER)))

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import serial  # noqa: F401
        except ImportError:
            return "pyserial is not installed (pip install embeddedrig[serial])"
        resource = config.get("resource")
        if resource is None:
            return None  # nothing to check before a resource is known
        return find_serial_port(resource)[1]

    def _receive(self) -> bytes:
        return self._port.read(self._port.in_waiting or 1)

    def _transmit(self, data: bytes) -> None:
        self._port.write(data)
        self._port.flush()

    def _close_port(self) -> None:
        self._port.close()
