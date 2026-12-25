"""Fake OpenOCD server: the Tcl RPC port of an OpenOCD that keeps running and owns the probe.

Each request is a Tcl script terminated by ``0x1a``; the reply is its result, terminated the
same way. Like OpenOCD's port, a reply does not say whether the script failed: clients wrap
commands in ``catch``. Understood besides the commands of ``FakeOpenOcd``:

- ``catch {script} ?var?``: ``0``, or ``1`` when the script fails; ``var`` gets the result or
  the error message
- ``capture {script}``: what the script logged, or its result if it logged nothing
- ``set var ?value?``, ``version``

``shutdown`` and ``exit`` fail: the OpenOCD is shared, and a client must not stop it. Set
``bench_gdb_attached`` to ``"1"`` in ``variables`` to act as if a debugger were attached.
"""

from __future__ import annotations

import socketserver
import threading
from collections.abc import Callable
from typing import Any

from embeddedrig.simulators.dummy_device.fake_tools import (
    FakeOpenOcd,
    Shutdown,
    ToolError,
    tcl_words,
)

VERSION = "Open On-Chip Debugger 0.12.0 (embeddedrig dummy device)"
_EOM = b"\x1a"


class OpenOcdServer:
    def __init__(self, probe: Callable[..., dict[str, Any]], host: str = "127.0.0.1", port: int = 0) -> None:
        self.variables: dict[str, str] = {}
        self._log: list[str] = []
        self._lock = threading.Lock()
        self.openocd = FakeOpenOcd(probe, log=self._log.append, initialized=True)
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self._server = socketserver.ThreadingTCPServer((host, port), _make_handler(self.evaluate))
        self._server.daemon_threads = True
        self.host, self.port = self._server.server_address[:2]
        # close() waits for the server's next poll (0.5 s by default), at every stop
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True, name="openocd"
        )

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        """Stop serving; closing twice is fine (tests close it to take the port away)."""
        if self._thread.is_alive():
            self._server.shutdown()
        self._server.server_close()

    def evaluate(self, script: str) -> str:
        """Run ``script`` as one RPC request; return its result or error message."""
        with self._lock:
            try:
                return self._script(script)
            except ToolError as exc:
                return str(exc)
            finally:
                self._log.clear()

    def _script(self, script: str) -> str:
        result = ""
        for words in tcl_words(script):
            result = self._command(words)
        return result

    def _command(self, words: list[str]) -> str:
        name, args = words[0], words[1:]
        if name == "catch":
            try:
                result, code = self._script(args[0] if args else ""), "0"
            except ToolError as exc:
                result, code = str(exc), "1"
            if len(args) > 1:
                self.variables[_var(args[1])] = result
            return code
        if name == "capture":
            start = len(self._log)
            try:
                result = self._script(args[0] if args else "")
                return "".join(line + "\n" for line in self._log[start:]) or result
            finally:
                del self._log[start:]
        if name == "set":
            if not args:
                raise ToolError('wrong # args: should be "set varName ?newValue?"')
            if len(args) > 1:
                self.variables[_var(args[0])] = args[1]
            if _var(args[0]) not in self.variables:
                raise ToolError(f"can't read \"{args[0]}\": no such variable")
            return self.variables[_var(args[0])]
        if name == "version":
            return VERSION
        try:
            self.openocd.run(words)
        except Shutdown:
            raise ToolError(f"fake openocd server: '{name}' would stop the OpenOCD that other clients share") from None
        return ""


def _var(name: str) -> str:
    return name.removeprefix("::")


def _make_handler(evaluate: Callable[[str], str]) -> type[socketserver.BaseRequestHandler]:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            buf = b""
            while chunk := self.request.recv(4096):
                buf += chunk
                while _EOM in buf:
                    request, buf = buf.split(_EOM, 1)
                    reply = evaluate(request.decode(errors="replace"))
                    self.request.sendall(reply.encode() + _EOM)

    return Handler
