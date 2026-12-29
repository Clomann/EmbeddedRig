"""Transport interface (open, close, send, receive, reconnect).

Two shapes exist, declared by ``KIND``:

- ``stream``: a byte stream (serial, TCP, RTT)
- ``request``: request/response (HTTP)

Protocols declare which kind they need, so the factory can reject incompatible pairs.
Metadata class attributes: ``KIND``, ``HOSTS``, ``REQUIRES_EXE``, ``RESOURCE_TYPES``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from embeddedrig.core.host import HostContext

TransportKind = Literal["stream", "request"]
# progress(bytes sent, bytes in total) while a request body goes out
TransferProgress = Callable[[int, int], None]


class Transport(ABC):
    KIND: ClassVar[TransportKind]
    HOSTS: ClassVar[frozenset[str] | None] = None
    REQUIRES_EXE: ClassVar[tuple[str, ...]] = ()
    RESOURCE_TYPES: ClassVar[frozenset[str] | None] = None
    SETTINGS: ClassVar[frozenset[str] | None] = None  # the keys it reads; ``None``: it doesn't say

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        self.config = config
        self.ctx = ctx

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return None

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @property
    @abstractmethod
    def is_open(self) -> bool: ...


class StreamTransport(Transport):
    KIND = "stream"

    @abstractmethod
    def send(self, data: bytes) -> None: ...

    @abstractmethod
    def receive(self, timeout: float) -> bytes:
        """Return available bytes, waiting at most ``timeout`` seconds (may return b"")."""

    def settle(self) -> None:
        """Before a command: let what others caused on the line end first, so that it isn't taken for
        the reply. Nothing to do on a line of one's own."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


class RequestTransport(Transport):
    KIND = "request"

    @abstractmethod
    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        progress: TransferProgress | None = None,
        retry: bool = True,
    ) -> Response:
        """Send a request; ``progress`` follows the body as it goes out (when supported).
        A connection that breaks after it was made raises ``ConnectionLost``; with ``retry=False``
        the request isn't sent again then, as the device may have acted on it."""
