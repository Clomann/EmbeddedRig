"""Probe port: a TCP stand-in for the debug link (SWD) between probe and device.

One JSON object per line in each direction. Requests: ``{"cmd": "flash", "data": <base64>}``,
``{"cmd": "erase"}``, ``{"cmd": "reset", "kind": "hard"|"soft"|"halt"}``, ``{"cmd": "halt"}``,
``{"cmd": "resume"}``, ``{"cmd": "info"}``, and ``{"cmd": "signals"}`` for what a logic
analyzer sees: ``"channels": {"0": {"frequency_hz": ..., "duty": ...}}`` (the PWM output).
Replies: ``{"ok": true, ...}`` or ``{"ok": false, "error": "..."}``.
"""

from __future__ import annotations

import base64
import binascii
import json
import socketserver
import threading
from typing import Any

from embeddedrig.simulators.dummy_device.device import DummyDevice


class ProbeServer:
    def __init__(self, device: DummyDevice, host: str = "127.0.0.1", port: int = 0) -> None:
        self.device = device
        handler = _make_handler(self.dispatch)
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self._server = socketserver.ThreadingTCPServer((host, port), handler)
        self._server.daemon_threads = True
        self.host, self.port = self._server.server_address[:2]
        # close() waits for the server's next poll (0.5 s by default), at every stop
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True, name="probe"
        )

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        """Answer one request; the TCP handler and in-process servers share this."""
        dev, cmd = self.device, req.get("cmd")
        if cmd == "flash":
            try:
                data = base64.b64decode(req.get("data", ""), validate=True)
            except (binascii.Error, ValueError):
                return {"ok": False, "error": "data is not valid base64"}
            dev.flash(data)
        elif cmd == "erase":
            dev.erase()
        elif cmd == "reset":
            try:
                dev.reset(req.get("kind", "hard"))
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        elif cmd == "halt":
            dev.halt()
        elif cmd == "resume":
            dev.resume()
        elif cmd == "signals":
            frequency, duty = dev.pwm()
            return {"ok": True, **dev.info(), "channels": {"0": {"frequency_hz": frequency, "duty": duty}}}
        elif cmd != "info":
            return {"ok": False, "error": f"unknown command {cmd!r}"}
        return {"ok": True, **dev.info()}


def _make_handler(dispatch: Any) -> type[socketserver.StreamRequestHandler]:
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            for raw in self.rfile:
                try:
                    req = json.loads(raw)
                    reply = dispatch(req) if isinstance(req, dict) else {"ok": False, "error": "not an object"}
                except json.JSONDecodeError:
                    reply = {"ok": False, "error": "invalid JSON"}
                self.wfile.write(json.dumps(reply).encode() + b"\n")
                self.wfile.flush()

    return Handler
