"""Host context: OS, available executables, device enumeration.

Implementations receive a ``HostContext`` in ``check_available`` and in their constructor.
It is a plain data object so that implementations may import it without depending on the
rest of the core.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


def _normalize_os(platform: str) -> str:
    if platform.startswith("linux"):
        return "linux"
    if platform in ("win32", "cygwin"):
        return "win32"
    return platform  # "darwin", ...


@dataclass(frozen=True)
class HostContext:
    os: str
    which: Callable[[str], str | None] = field(default=shutil.which, repr=False)

    @classmethod
    def current(cls) -> HostContext:
        return cls(os=_normalize_os(sys.platform))


def find_serial_port(resource: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (device path or URL, None) or (None, reason). A ``path`` may be a pyserial URL
    such as ``socket://host:port``; whether it answers shows only when it is opened."""
    path, match = resource.get("path"), resource.get("match")
    if path:
        if "${" in str(path):
            return None, f"unset environment variable in {path}"
        if "://" in str(path):
            return str(path), None
        return (str(path), None) if os.path.exists(str(path)) else (None, f"{path} does not exist")
    if match:
        from serial.tools import list_ports

        keys = {"serial": "serial_number"}
        for port in list_ports.comports():
            if all(str(getattr(port, keys.get(k, k), None)).lower() == str(v).lower() for k, v in match.items()):
                return port.device, None
        return None, f"no USB serial port matching {match}"
    return None, "serial_port resource needs 'path' or 'match'"


def open_serial_port(path: str, baudrate: int, timeout: float) -> Any:
    """Open a serial device or a pyserial URL (``socket://host:port``, e.g. a simulator's UART
    or an RTT server). Devices are opened exclusively on POSIX hosts. Raises pyserial's
    ``SerialException``, ``OSError`` or ``ValueError``."""
    import serial

    kwargs: dict[str, Any] = {"exclusive": True} if os.name == "posix" and "://" not in path else {}
    return serial.serial_for_url(path, baudrate=baudrate, timeout=timeout, **kwargs)
