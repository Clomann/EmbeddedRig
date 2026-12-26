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
        problem = serial_path_problem(str(path))
        return (None, problem) if problem else (str(path), None)
    if match:
        from serial.tools import list_ports

        keys = {"serial": "serial_number"}
        for port in list_ports.comports():
            if all(str(getattr(port, keys.get(k, k), None)).lower() == str(v).lower() for k, v in match.items()):
                return port.device, None
        return None, f"no USB serial port matching {match}"
    return None, "serial_port resource needs 'path' or 'match'"


def serial_path_problem(path: str) -> str | None:
    """Why the device path isn't a serial port now, ``None`` if it is."""
    return serial_path_mistake(path) or (None if os.path.exists(path) else f"{path} does not exist")


def serial_path_mistake(path: str) -> str | None:
    """Why the path can never be a serial port, whatever is plugged in: it is a directory, e.g. a
    by-id folder whose variable for the port's name is empty (the folder itself may be missing
    while no port is there)."""
    if path.endswith("/") or os.path.isdir(path):
        return f"{path} is a directory, not a serial port (is the variable for its name empty?)"
    return None


def open_serial_port(path: str, baudrate: int, timeout: float) -> Any:
    """Open a serial device or a pyserial URL (``socket://host:port``, e.g. a simulator's UART
    or an RTT server). Devices are opened exclusively on POSIX hosts. Raises pyserial's
    ``SerialException``, ``OSError`` or ``ValueError``."""
    import serial

    kwargs: dict[str, Any] = {"exclusive": True} if os.name == "posix" and "://" not in path else {}
    return serial.serial_for_url(path, baudrate=baudrate, timeout=timeout, **kwargs)
