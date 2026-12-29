"""Serial transport (UART, USB CDC) for line-based device interfaces.

Interface parameters: ``baud`` (default 115200). The resource gives ``path`` (a device or a
URL such as ``socket://host:port``) or a USB ``match`` (vid, pid, serial). Needs pyserial (``pip install 'embeddedrig[serial]'``).
"""

from __future__ import annotations

from typing import Any

from embeddedrig.core.errors import ResourceUnavailable
from embeddedrig.core.host import HostContext, find_serial_port, open_serial_port
from embeddedrig.device.transports.base import StreamTransport


class SerialTransport(StreamTransport):
    RESOURCE_TYPES = frozenset({"serial_port"})
    SETTINGS = frozenset({"baud"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.baud = int(config.get("baud", 115200))
        self._port: Any = None

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import serial  # noqa: F401
        except ImportError:
            return "pyserial not installed (pip install 'embeddedrig[serial]')"
        return find_serial_port(config.get("resource") or {})[1]

    def open(self) -> None:
        import serial

        path, reason = find_serial_port(self.config.get("resource") or {})
        if path is None:
            raise ResourceUnavailable(f"serial port unavailable: {reason}")
        try:
            self._port = open_serial_port(path, self.baud, timeout=0)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ResourceUnavailable(f"cannot open {path}: {exc}") from exc

    def close(self) -> None:
        if self._port is not None:
            self._port.close()
            self._port = None

    @property
    def is_open(self) -> bool:
        return self._port is not None and self._port.is_open

    def send(self, data: bytes) -> None:
        self._port.write(data)
        self._port.flush()

    def receive(self, timeout: float) -> bytes:
        port = self._port
        if port is None:
            return b""
        port.timeout = timeout
        data = port.read(1)
        if data and port.in_waiting:
            port.timeout = 0
            data += port.read(port.in_waiting)
        return data
