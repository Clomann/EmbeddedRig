"""Serial console backend (pyserial): background reader, ring buffer, cursors and expect.

Profile parameters: the ``resource`` is a ``serial_port`` with ``path`` or a USB ``match``
(``vid``, ``pid``, ``serial``); ``baud`` (default 115200); ``buffer`` in characters (default
1 000 000). The port is opened exclusively on POSIX hosts.
"""

from __future__ import annotations

import codecs
import os
import re
import threading
import time
from typing import Any

from embedmcp.bench.backends.base import Backend
from embedmcp.bench.capabilities.console import Console, ConsoleChunk, ExpectMatch
from embedmcp.core.errors import ExpectMismatch, InvalidArgument, ResourceUnavailable
from embedmcp.core.host import HostContext

_TAIL = 1000


def _find_port(resource: dict[str, Any]) -> tuple[str | None, str | None]:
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


class SerialConsoleBackend(Backend, Console):
    PROVIDES = frozenset({"console"})
    RESOURCE_TYPES = frozenset({"serial_port"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        import serial

        path, reason = _find_port(config.get("resource") or {})
        if path is None:
            raise ResourceUnavailable(f"console port unavailable: {reason}")
        self.path = path
        self.limit = int(config.get("buffer", 1_000_000))
        kwargs: dict[str, Any] = {"exclusive": True} if os.name == "posix" else {}
        try:
            self._port = serial.Serial(path, baudrate=int(config.get("baud", 115200)), timeout=0.05, **kwargs)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ResourceUnavailable(f"cannot open {path}: {exc}") from exc
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._text = ""
        self._base = 0  # cursor of self._text[0]
        self._expect_pos = 0
        self._error: str | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name=f"console {path}")
        self._thread.start()

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import serial  # noqa: F401
        except ImportError:
            return "pyserial is not installed (pip install embedmcp[serial])"
        resource = config.get("resource")
        if resource is None:
            return None  # nothing to check before a resource is known
        return _find_port(resource)[1]

    # -- Console ---------------------------------------------------------------------
    def send(self, data: str) -> None:
        self._raise_if_broken()
        self._port.write(data.encode())
        self._port.flush()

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
        self._port.close()

    # -- reader ----------------------------------------------------------------------
    def _raise_if_broken(self) -> None:
        if self._error:
            raise ResourceUnavailable(f"console {self.path} failed: {self._error}")

    def _read_loop(self) -> None:
        import serial

        while not self._stop.is_set():
            try:
                data = self._port.read(self._port.in_waiting or 1)
            except (serial.SerialException, OSError, TypeError) as exc:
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
