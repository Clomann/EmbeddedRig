"""Dummy REST API over HTTP.

``GET /api/health`` (``{"ok": true}``), ``GET /api/version`` (``{"firmware", "hw_rev"}``),
``GET /api/status`` (mode, uptime, sensors), ``PUT /api/mode`` with ``{"mode": ...}``
(204, or 400 with ``{"error"}``), and the update endpoints ``/iap/*`` (``iap.py``). While the app does not run (booting, halted, bootloader)
the device drops every connection without an answer, like a device that is down.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from embeddedrig.simulators.dummy_device.device import HW_REVISION, DummyDevice
from embeddedrig.simulators.dummy_device.iap import Iap


class RestServer:
    def __init__(self, device: DummyDevice, host: str = "127.0.0.1", port: int = 0) -> None:
        self.device = device
        self.iap = Iap(device)
        handler = _make_handler(device, self.iap)
        ThreadingHTTPServer.allow_reuse_address = True
        self._server = ThreadingHTTPServer((host, port), handler)
        self._server.daemon_threads = True
        self.host, self.port = self._server.server_address[:2]
        # close() waits for the server's next poll (0.5 s by default), at every stop
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True, name="rest"
        )

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _make_handler(device: DummyDevice, iap: Iap) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _reply(self, status: int, body: Any = None) -> None:
            data = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _down(self) -> bool:
            if device.running:
                return False
            self.close_connection = True
            return True

        def do_GET(self) -> None:
            if self._down():
                return
            if self.path == "/api/health":
                self._reply(200, {"ok": True})
            elif self.path == "/api/version":
                version = device.image.version if device.image else None
                self._reply(200, {"firmware": version, "hw_rev": HW_REVISION})
            elif self.path == "/api/status":
                self._reply(200, device.status())
            elif self.path == "/iap/prepare":
                self._reply(200, iap.prepare())
            elif self.path == "/iap/status":
                self._reply(200, iap.status())
            elif self.path == "/iap/apply":
                self._reply(200, iap.apply())
            else:
                self._reply(404, {"error": f"no such resource {self.path}"})

        def do_PUT(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            if self._down():
                return
            if self.path != "/api/mode":
                self._reply(404, {"error": f"no such resource {self.path}"})
                return
            try:
                mode = json.loads(raw or b"{}").get("mode")
                device.set_mode(str(mode))
            except (ValueError, AttributeError) as exc:
                self._reply(400, {"error": str(exc)})
                return
            self._reply(204)

        def do_POST(self) -> None:
            total = int(self.headers.get("Content-Length") or 0)
            if self._down() or self.path != "/iap/upload":
                self.rfile.read(total)
                if not self.close_connection:
                    self._reply(404, {"error": f"no such resource {self.path}"})
                return
            data = bytearray()
            iap.receiving(0, total)
            while len(data) < total:  # count the body as it arrives, like the device's ingest
                chunk = self.rfile.read(min(4096, total - len(data)))
                if not chunk:
                    break
                data += chunk
                iap.receiving(len(data), total)
            iap.upload(bytes(data), total)
            if len(data) < total:  # the client went away mid-upload
                self.close_connection = True
                return
            self._reply(200, {"ok": True})

    return Handler
