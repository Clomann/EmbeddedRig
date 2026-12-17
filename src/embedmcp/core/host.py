"""Host context: OS, available executables, device enumeration.

Implementations receive a ``HostContext`` in ``check_available`` and in their constructor.
It is a plain data object so that implementations may import it without depending on the
rest of the core.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field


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
