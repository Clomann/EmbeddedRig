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
    """Return (device path, None) or (None, reason)."""
    path, match = resource.get("path"), resource.get("match")
    if path:
        if "${" in str(path):
            return None, f"unset environment variable in {path}"
        return (str(path), None) if os.path.exists(str(path)) else (None, f"{path} does not exist")
    if match:
        from serial.tools import list_ports

        keys = {"serial": "serial_number"}
        for port in list_ports.comports():
            if all(str(getattr(port, keys.get(k, k), None)).lower() == str(v).lower() for k, v in match.items()):
                return port.device, None
        return None, f"no USB serial port matching {match}"
    return None, "serial_port resource needs 'path' or 'match'"
