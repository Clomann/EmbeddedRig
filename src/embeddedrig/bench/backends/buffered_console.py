"""What the serial console backends share: a background reader, a ring buffer, cursors and expect.

A backend opens its port, calls ``_start`` and says how to receive, transmit and close; it keeps
no output itself. One that can also ``_reopen`` its port survives that the port disappears, as a chip's
own USB port does with every reset: the reader opens it again once it is back. Until then ``send`` and
``expect`` wait, for at most ``BACK_WITHIN_S``.
"""

from __future__ import annotations

import codecs
import re
import threading
import time
from abc import abstractmethod
from collections.abc import Callable

from embeddedrig.bench.capabilities.console import ConsoleChunk, ExpectMatch, StreamConsole
from embeddedrig.core.errors import ExpectMismatch, InvalidArgument, ResourceUnavailable

DEFAULT_BUFFER = 1_000_000  # characters
BACK_WITHIN_S = 10.0  # a port gone for longer fails the console, until it is back
_RETRY_S = 0.05
_TAIL = 1000


class BufferedConsole(StreamConsole):
    CAN_REOPEN = False

    def _start(self, path: str, limit: int) -> None:
        """Start reading; ``path`` names the port in messages."""
        self.path, self.limit = path, limit
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._text = ""
        self._base = 0  # cursor of self._text[0]
        self._expect_pos = 0
        self._gone: str | None = None  # why the port is away, while it may still come back
        self._error: str | None = None
        self._listeners: list[Callable[[bytes], None]] = []
        self._active_at = time.monotonic()  # when something was last received or sent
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

    def _reopen(self) -> bool:
        """Open the port again after it disappeared; whether it is open. Called by the reader thread
        only, and only if ``CAN_REOPEN``."""
        return False

    # -- Console -----------------------------------------------------------------------
    def send(self, data: str) -> None:
        self.send_bytes(data.encode())

    def send_bytes(self, data: bytes) -> None:
        with self._cond:
            self._cond.wait_for(lambda: self._error or not self._gone)  # the reader ends either
            if self._error:
                raise ResourceUnavailable(f"console {self.path} failed: {self._error}")
        self._transmit(data)
        self._active_at = time.monotonic()

    def listen(self, listener: Callable[[bytes], None]) -> Callable[[], None]:
        with self._cond:
            self._listeners.append(listener)

        def stop() -> None:
            with self._cond:
                self._listeners.remove(listener)

        return stop

    @property
    def is_up(self) -> bool:
        with self._cond:
            return self._gone is None and not self._stop.is_set()

    @property
    def quiet_s(self) -> float:
        return time.monotonic() - self._active_at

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
                    if lost := self._error or self._gone:
                        raise ResourceUnavailable(f"console {self.path} failed: {lost}", tail=tail)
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
                if self._stop.is_set() or not self._back(str(exc) or type(exc).__name__):
                    return
                continue
            if not data:
                continue
            text = self._decoder.decode(data)
            self._active_at = time.monotonic()
            with self._cond:
                for listener in self._listeners:
                    listener(data)
                self._text += text
                excess = len(self._text) - self.limit
                if excess > 0:
                    self._text = self._text[excess:]
                    self._base += excess
                self._cond.notify_all()

    def _back(self, reason: str) -> bool:
        """The port is gone: wait until it is open again. False if it won't be."""
        with self._cond:
            self._gone = reason
            if not self.CAN_REOPEN:
                self._error = reason
            self._cond.notify_all()
        if not self.CAN_REOPEN:
            return False
        deadline = time.monotonic() + BACK_WITHIN_S
        while True:
            if self._stop.wait(_RETRY_S):  # before each try: a port may open and fail over and over
                self._fail("closed")
                return False
            if self._reopen():
                break
            if self._error is None and time.monotonic() >= deadline:
                self._fail(f"{reason}; not back within {BACK_WITHIN_S:g} s")
        self._decoder.reset()  # half a character may have been lost with the port
        with self._cond:
            self._gone = self._error = None
            self._cond.notify_all()
        return True

    def _fail(self, reason: str) -> None:
        with self._cond:
            self._error = reason
            self._cond.notify_all()
