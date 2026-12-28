"""Console interface (send, cursor-based read, expect).

Output is buffered continuously; readers pass the cursor they got last time so no output is
lost between calls.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConsoleChunk:
    text: str
    start: int  # cursor of the first character in ``text``
    end: int  # cursor to pass as ``since`` next time
    dropped: int = 0  # characters lost because the buffer overflowed


@dataclass(frozen=True)
class ExpectMatch:
    text: str
    groups: dict[str, str] = field(default_factory=dict)
    end: int = 0  # cursor just after the match


class Console(ABC):
    @abstractmethod
    def send(self, data: str) -> None: ...

    @abstractmethod
    def read(self, since: int | None = None) -> ConsoleChunk:
        """Return output after cursor ``since`` (``None``: everything still buffered)."""

    @abstractmethod
    def expect(self, pattern: str, timeout: float, since: int | None = None) -> ExpectMatch:
        """Wait for regex ``pattern`` in output after ``since`` (``None``: after the previous
        match); raise ``ExpectMismatch`` with the output tail on timeout."""

    @property
    def cursor(self) -> int:
        """Cursor at the end of the output received so far."""
        return self.read().end


class StreamConsole(Console):
    """A console on a byte stream that a device interface can use as well (decision 0014)."""

    @abstractmethod
    def send_bytes(self, data: bytes) -> None: ...

    @abstractmethod
    def listen(self, listener: Callable[[bytes], None]) -> Callable[[], None]:
        """Call ``listener`` with all bytes that arrive from now on, in order and from the reader's
        thread; return a function that ends it."""

    @property
    @abstractmethod
    def is_up(self) -> bool:
        """Whether the port is there."""

    @property
    @abstractmethod
    def quiet_s(self) -> float:
        """Seconds since something was last received or sent."""
