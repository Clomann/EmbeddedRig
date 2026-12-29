"""Serial console backend (pyserial).

Profile parameters: the ``resource`` is a ``serial_port`` with ``path`` (a device or a URL
such as ``socket://host:port``) or a USB ``match`` (``vid``, ``pid``, ``serial``); ``baud``
(default 115200); ``buffer`` in characters (default 1 000 000). Devices are opened exclusively
on POSIX hosts.

A device that disappears is opened again once it is back, as after a reset of a board whose USB port is
the chip's own. What the board prints before that is lost. Give such a port a name that stays the same:
one under ``/dev/serial/by-path`` if the bootloader reports another USB product or serial number.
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
    SETTINGS = frozenset({"baud", "buffer"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        import serial

        path, reason = find_serial_port(config.get("resource") or {})
        if path is None:
            raise ResourceUnavailable(f"console port unavailable: {reason}")
        try:
            self._port = self._open(path)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ResourceUnavailable(f"cannot open {path}: {exc}") from exc
        self.CAN_REOPEN = "://" not in path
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

    def _open(self, path: str) -> Any:
        return open_serial_port(path, int(self.config.get("baud", 115200)), timeout=0.05)

    def _reopen(self) -> bool:
        self._port.close()
        path, _ = find_serial_port(self.config.get("resource") or {})  # a USB match may have moved
        if path is None:
            return False
        try:
            self._port = self._open(path)
        except Exception:  # noqa: BLE001 - not ready yet, also a termios.error; the reader tries again
            return False
        return True

    def _receive(self) -> bytes:
        return self._port.read(self._port.in_waiting or 1)

    def _transmit(self, data: bytes) -> None:
        try:
            self._port.write(data)
            self._port.flush()
        except Exception as exc:  # the port just went; also a termios.error, which is no OSError
            raise ResourceUnavailable(f"console {self.path} failed: {exc}") from exc

    def _close_port(self) -> None:
        self._port.close()
