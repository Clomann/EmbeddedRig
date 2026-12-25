"""What the serial console backends share: a background reader, a ring buffer, cursors and expect.

A backend opens its port, calls ``_start`` and says how to receive, transmit and close; it keeps
no output itself.
"""

from __future__ import annotations

import codecs
import re
import threading
import time
from abc import abstractmethod

from embeddedrig.bench.capabilities.console import Console, ConsoleChunk, ExpectMatch
from embeddedrig.core.errors import ExpectMismatch, InvalidArgument, ResourceUnavailable

DEFAULT_BUFFER = 1_000_000  # characters
_TAIL = 1000


class BufferedConsole(Console):
    def _start(self, path: str, limit: int) -> None:
        """Start reading; ``path`` names the port in messages."""
        self.path, self.limit = path, limit
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._text = ""
        self._base = 0  # cursor of self._text[0]
        self._expect_pos = 0
        self._error: str | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name=f"console {path}")
        self._thread.start()

    # -- the port ----------------------------------------------------------------------
    @abstractmethod
    def _receive(self) -> bytes:
        """What has arrived, waiting briefly for it (``b""``: nothing). Raises when the port is
        gone (``OSError``, ``TypeError``). Called by the reader thread only."""

    @abstractmethod
    def _transmit(self, data: bytes) -> None: ...

    @abstractmethod
    def _close_port(self) -> None: ...

    # -- Console -----------------------------------------------------------------------
    def send(self, data: str) -> None:
        if self._error:
            raise ResourceUnavailable(f"console {self.path} failed: {self._error}")
        self._transmit(data.encode())

    def read(self, since: int | None = None) -> ConsoleChunk:
        with self._cond:
            end = self._base + len(self._text)
            start = self._base if since is None else min(max(since, self._base), end)
            dropped = max(0, self._base - since) if since is not None else 0
            return ConsoleChunk(self._text[start - self._base :], start, end, dropped)

    @property
    def cursor(self) -> int:
        with self._cond:
            return self._base + len(self._text)

    def expect(self, pattern: str, timeout: float, since: int | None = None) -> ExpectMatch:
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            raise InvalidArgument(f"invalid pattern {pattern!r}: {exc}") from exc
        deadline = time.monotonic() + timeout
        with self._cond:
            start = self._expect_pos if since is None else since
            while True:
                offset = max(start, self._base)
                m = regex.search(self._text, offset - self._base)
                if m:
                    self._expect_pos = self._base + m.end()
                    groups = {str(i): g for i, g in enumerate(m.groups(), 1) if g is not None}
                    groups.update({k: v for k, v in m.groupdict().items() if v is not None})
                    return ExpectMatch(m.group(0), groups, self._expect_pos)
                left = deadline - time.monotonic()
                if self._error or left <= 0:
                    tail = self._text[offset - self._base :][-_TAIL:]
                    if self._error:
                        raise ResourceUnavailable(f"console {self.path} failed: {self._error}", tail=tail)
                    raise ExpectMismatch(
                        f"{pattern!r} not seen within {timeout:g} s",
                        pattern=pattern,
                        since=offset,
                        tail=tail,
                    )
                self._cond.wait(left)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self._close_port()

    # -- reader ------------------------------------------------------------------------
    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._receive()
            except (OSError, TypeError) as exc:  # the port is gone (pyserial's SerialException is an OSError)
                if self._stop.is_set():
                    return
                with self._cond:
                    self._error = str(exc) or type(exc).__name__
                    self._cond.notify_all()
                return
            if not data:
                continue
            text = self._decoder.decode(data)
            with self._cond:
                self._text += text
                excess = len(self._text) - self.limit
                if excess > 0:
                    self._text = self._text[excess:]
                    self._base += excess
                self._cond.notify_all()
