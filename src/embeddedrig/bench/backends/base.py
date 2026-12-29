"""Backend base class.

A backend owns the session to one physical tool and can provide several capabilities.
Metadata is declared as class attributes, read by the core's registry:

- ``PROVIDES``: capability kinds this backend offers (keys of ``CAPABILITY_INTERFACES``)
- ``HOSTS``: host OS names it runs on (``None``: any)
- ``REQUIRES_EXE``: executables that must be on ``PATH``
- ``RESOURCE_TYPES``: bench resource types it can drive (``None``: any)
- ``RUNS_ON``: whether it can run its tool on another host (a capability's ``runs_on``, given to
  it as ``tool_host``; see ``bench/tool_host.py``)
- ``SETTINGS``: the keys it reads from the capability's block in a target profile, and
  ``RESOURCE_SETTINGS`` those from a bench resource that names it as ``backend``. Others are reported
  as mistakes. ``None``: any key can have a meaning, so nothing is reported
- ``PRIORITY``: order for ``driver: auto`` without ``prefer`` (lower first)
"""

from __future__ import annotations

from typing import Any, ClassVar

from embeddedrig.core.errors import ConfigError, NotSupported
from embeddedrig.core.host import HostContext


class Backend:
    PROVIDES: ClassVar[frozenset[str]] = frozenset()
    HOSTS: ClassVar[frozenset[str] | None] = None
    REQUIRES_EXE: ClassVar[tuple[str, ...]] = ()
    RESOURCE_TYPES: ClassVar[frozenset[str] | None] = None
    RUNS_ON: ClassVar[bool] = False
    PRIORITY: ClassVar[int] = 100
    SETTINGS: ClassVar[frozenset[str] | None] = None
    RESOURCE_SETTINGS: ClassVar[frozenset[str] | None] = None

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        self.config = config
        self.ctx = ctx

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        """Return ``None`` if usable, otherwise the reason it is not."""
        return None

    def capability(self, kind: str) -> Any:
        """Return the object implementing capability ``kind`` (by default: the backend itself)."""
        if kind not in self.PROVIDES:
            raise NotSupported(f"backend {type(self).__name__} does not provide '{kind}'")
        return self

    def close(self) -> None:
        """Release the session to the physical tool."""


def memory_region(memory: dict[str, Any] | None, name: str) -> tuple[int, int] | None:
    """The region ``name`` (``ram``, ``flash``) of a board's ``memory`` as (base, size), if it is
    declared."""
    region = (memory or {}).get(name) or {}
    if region.get("base") is None or region.get("size") is None:
        return None
    return _number(region["base"]), _number(region["size"])


def _number(value: Any) -> int:
    """``0x20000000``, ``20K``, ``2M`` or an integer."""
    if isinstance(value, int):
        return value
    text = str(value).strip().upper()
    scale = {"K": 1024, "M": 1024 * 1024}.get(text[-1:], 1)
    try:
        return int(text[:-1] if scale > 1 else text, 0) * scale
    except ValueError as exc:
        raise ConfigError(f"board memory: not a size or address: {value!r}") from exc
