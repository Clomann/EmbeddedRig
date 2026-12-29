"""Protocol interface.

A protocol turns an operation binding (from the API profile) plus arguments into traffic on a
transport, and the reply into a result. Unsolicited messages become events.
Metadata class attribute: ``REQUIRES_TRANSPORT`` (``"stream"`` or ``"request"``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from embeddedrig.core.host import HostContext
from embeddedrig.device.transports.base import TransferProgress


@dataclass(frozen=True)
class Event:
    name: str
    data: dict[str, Any] = field(default_factory=dict)
    cursor: int = 0
    timestamp: float = 0.0


class DeviceProtocol(ABC):
    REQUIRES_TRANSPORT: ClassVar[str]
    SETTINGS: ClassVar[frozenset[str] | None] = None  # the keys it reads; ``None``: it doesn't say

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        self.config = config
        self.ctx = ctx

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return None

    @abstractmethod
    def bind(self, transport: Any) -> None:
        """Attach to an opened transport of kind ``REQUIRES_TRANSPORT``."""

    @abstractmethod
    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        """Execute one operation binding and return its decoded result. ``progress``
        follows a large request body as it goes out, where the transport can tell."""

    def watch(self, events: dict[str, dict[str, Any]]) -> None:
        """Collect these events (operation name -> binding) from now on. Default: none."""

    def events(self, since: int | None = None) -> tuple[list[Event], int]:
        """Buffered events after cursor ``since`` and the cursor after them. Default: none."""
        return [], 0

    def close(self) -> None:
        """Stop background work; the transport is closed separately."""
