"""Backend base class.

A backend owns the session to one physical tool and can provide several capabilities.
Metadata is declared as class attributes, read by the core's registry:

- ``PROVIDES``: capability kinds this backend offers (keys of ``CAPABILITY_INTERFACES``)
- ``HOSTS``: host OS names it runs on (``None``: any)
- ``REQUIRES_EXE``: executables that must be on ``PATH``
- ``RESOURCE_TYPES``: bench resource types it can drive (``None``: any)
- ``PRIORITY``: order for ``driver: auto`` without ``prefer`` (lower first)
"""

from __future__ import annotations

from typing import Any, ClassVar

from embeddedrig.core.errors import NotSupported
from embeddedrig.core.host import HostContext


class Backend:
    PROVIDES: ClassVar[frozenset[str]] = frozenset()
    HOSTS: ClassVar[frozenset[str] | None] = None
    REQUIRES_EXE: ClassVar[tuple[str, ...]] = ()
    RESOURCE_TYPES: ClassVar[frozenset[str] | None] = None
    PRIORITY: ClassVar[int] = 100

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
