"""Configurable line-based text command protocol (a firmware's test shell or AT-style API).

Interface parameters::

    test_api: { transport: serial, protocol: text-commands,
                eol: "\\r\\n",                   # appended to every command
                echo: false,                     # true: the device echoes the command line
                end: { prompt: "> " },           # or { line: '^(OK|ERR)' } or { quiet: 0.3 }
                error: '^ERR (?P<code>\\d+)',    # a matching reply line is a device error
                timeout: 1.0 }

Binding keys::

    { send: "mode {mode}", expect: '^OK',      # a reply line must match
      parse: 'fw=(?P<fw>\\S+)' | key_value | json }

Unsolicited lines that match an event binding (``{ match: '<regex>' }``) become events, never
part of a reply. A background reader keeps every byte in a raw log for exploration
(``raw_send``/``raw_read``).
"""

from __future__ import annotations

import codecs
import json
import re
import threading
import time
from typing import Any

from embeddedrig.core.errors import DeviceError, OperationTimeout
from embeddedrig.core.host import HostContext
from embeddedrig.device.protocols.base import DeviceProtocol, Event
from embeddedrig.device.protocols.templates import fill
from embeddedrig.device.transports.base import StreamTransport, TransferProgress

_MAX_ITEMS = 10_000
_MAX_RAW = 1_000_000
_KEY_VALUE = re.compile(r"(\w+)=(\S+)")


class TextCommandsProtocol(DeviceProtocol):
    REQUIRES_TRANSPORT = "stream"
    SETTINGS = frozenset({"eol", "echo", "end", "error", "timeout"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.eol = str(config.get("eol", "\r\n"))
        self.echo = bool(config.get("echo", False))
        end = config.get("end") or {}
        self.prompt: str | None = end.get("prompt")
        self.end_line = re.compile(end["line"]) if end.get("line") else None
        self.quiet = float(end.get("quiet", 0.3))
        self.error = re.compile(config["error"]) if config.get("error") else None
        self.timeout = float(config.get("timeout", 1.0))
        self._cond = threading.Condition()
        self._call_lock = threading.Lock()
        self._items: list[tuple[str, str]] = []  # ("line", text) or ("prompt", "")
        self._items_base = 0
        self._partial = ""
        self._raw = ""
        self._raw_base = 0
        self._events: list[Event] = []
        self._event_count = 0
        self._patterns: dict[str, re.Pattern[str]] = {}
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- wiring ------------------------------------------------------------------------
    def bind(self, transport: StreamTransport) -> None:
        self.transport = transport
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name="text-commands")
        self._thread.start()

    def watch(self, events: dict[str, dict[str, Any]]) -> None:
        self._patterns = {name: re.compile(b["match"]) for name, b in events.items() if b.get("match")}

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self.transport.receive(0.05)
            except Exception:  # noqa: BLE001 - port gone: stop reading
                return
            if data:
                self._feed(self._decoder.decode(data))

    def _feed(self, text: str) -> None:
        with self._cond:
            self._raw += text
            if len(self._raw) > _MAX_RAW:
                cut = len(self._raw) - _MAX_RAW
                self._raw, self._raw_base = self._raw[cut:], self._raw_base + cut
            self._partial += text
            while True:
                if self.prompt and self._partial.startswith(self.prompt):
                    self._items.append(("prompt", ""))
                    self._partial = self._partial[len(self.prompt) :]
                    continue
                if self.prompt and self._partial and self.prompt.startswith(self._partial):
                    break  # maybe the start of a prompt: wait for more
                newline = self._partial.find("\n")
                if newline < 0:
                    break
                line, self._partial = self._partial[:newline].rstrip("\r"), self._partial[newline + 1 :]
                if line.strip():
                    self._add_line(line)
            if len(self._items) > _MAX_ITEMS:
                cut = len(self._items) - _MAX_ITEMS
                self._items, self._items_base = self._items[cut:], self._items_base + cut
            self._cond.notify_all()

    def _add_line(self, line: str) -> None:
        for name, pattern in self._patterns.items():
            m = pattern.search(line)
            if m:
                self._events.append(Event(name, m.groupdict(), self._event_count, time.time()))
                self._event_count += 1
                del self._events[:-_MAX_ITEMS]
                return
        self._items.append(("line", line))

    # -- operations --------------------------------------------------------------------
    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        command = str(fill(binding.get("send", ""), args))
        with self._call_lock:
            self.transport.settle()
            with self._cond:
                start = self._items_base + len(self._items)
            self.transport.send((command + self.eol).encode())
            lines = self._wait_reply(command, start, timeout or self.timeout)
        if self.echo and lines and lines[0].strip() == command.strip():
            lines = lines[1:]
        if self.error:
            for line in lines:
                m = self.error.search(line)
                if m:
                    raise DeviceError(f"{command!r}: {line}", device_code=m.groupdict().get("code"), reply=lines)
        if binding.get("expect") and not any(re.search(binding["expect"], line) for line in lines):
            raise DeviceError(f"{command!r}: no reply line matches {binding['expect']!r}", reply=lines)
        return self._parse(binding.get("parse"), lines, command, has_expect="expect" in binding)

    def _wait_reply(self, command: str, start: int, timeout: float) -> list[str]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                items = self._items[max(0, start - self._items_base) :]
                lines = [text for kind, text in items if kind == "line"]
                if self.prompt and any(kind == "prompt" for kind, _ in items):
                    end = next(i for i, (kind, _) in enumerate(items) if kind == "prompt")
                    return [text for kind, text in items[:end] if kind == "line"]
                if self.end_line and any(self.end_line.search(line) for line in lines):
                    end = next(i for i, line in enumerate(lines) if self.end_line.search(line))
                    return lines[: end + 1]
                left = deadline - time.monotonic()
                if not self.prompt and not self.end_line and lines:
                    count = len(self._items)
                    if not self._cond.wait(min(self.quiet, max(left, 0))) or len(self._items) == count:
                        return lines  # quiet: nothing new for a while
                    continue
                if left <= 0:
                    raise OperationTimeout(f"{command!r}: no complete reply within {timeout:g} s", received=lines)
                self._cond.wait(left)

    @staticmethod
    def _parse(parse: Any, lines: list[str], command: str, has_expect: bool) -> Any:
        if parse is None:
            return None if has_expect or not lines else {"reply": lines}
        if parse == "key_value":
            return {k: v for line in lines for k, v in _KEY_VALUE.findall(line)}
        if parse == "json":
            try:
                return json.loads("\n".join(lines))
            except ValueError as exc:
                raise DeviceError(f"{command!r}: reply is not JSON", reply=lines) from exc
        pattern = re.compile(str(parse))
        for line in lines:
            m = pattern.search(line)
            if m:
                return m.groupdict() or m.group(0)
        raise DeviceError(f"{command!r}: no reply line matches {parse!r}", reply=lines)

    def events(self, since: int | None = None) -> tuple[list[Event], int]:
        with self._cond:
            since = since or 0
            return [e for e in self._events if e.cursor >= since], self._event_count

    # -- raw access --------------------------------------------------------------------
    def raw_send(self, data: bytes) -> None:
        self.transport.send(data)

    def raw_read(self, since: int | None, timeout: float) -> tuple[str, int, int]:
        """Text received after cursor ``since`` (waiting up to ``timeout`` for some), start, end."""
        deadline = time.monotonic() + timeout
        with self._cond:
            start = self._raw_base + len(self._raw) if since is None else max(since, self._raw_base)
            while self._raw_base + len(self._raw) <= start:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            end = self._raw_base + len(self._raw)
            return self._raw[start - self._raw_base :], start, end
