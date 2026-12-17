"""Serial transport (UART, USB CDC) for line-based device interfaces.

Interface parameters: ``baud`` (default 115200). The resource gives ``path`` or a USB
``match`` (vid, pid, serial). Needs pyserial (``pip install 'embedmcp[serial]'``).
"""

from __future__ import annotations

import os
from typing import Any

from embedmcp.core.errors import ResourceUnavailable
from embedmcp.core.host import HostContext, find_serial_port
from embedmcp.device.transports.base import StreamTransport


class SerialTransport(StreamTransport):
    RESOURCE_TYPES = frozenset({"serial_port"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.baud = int(config.get("baud", 115200))
        self._port: Any = None

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import serial  # noqa: F401
        except ImportError:
            return "pyserial not installed (pip install 'embedmcp[serial]')"
        return find_serial_port(config.get("resource") or {})[1]

    def open(self) -> None:
        import serial

        path, reason = find_serial_port(self.config.get("resource") or {})
        if path is None:
            raise ResourceUnavailable(f"serial port unavailable: {reason}")
        kwargs: dict[str, Any] = {"exclusive": True} if os.name == "posix" else {}
        try:
            self._port = serial.Serial(path, self.baud, timeout=0, **kwargs)
        except (serial.SerialException, OSError) as exc:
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
