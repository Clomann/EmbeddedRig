"""Updates of a device whose HTTP server answers in ways a real board's does: it takes the image
and redirects to a web page, restarts before its answer to ``apply`` is out, or refuses an image
by closing the connection. The simulator answers in JSON throughout, so the device here is a small
HTTP server of the test, with the dummy target's update profile."""

from __future__ import annotations

import json
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.simulators.dummy_device.image import build_image

TARGET = "odd-device"


class Board(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.version = "1.0.0"
        self.accepts = True  # False: it refuses the image and closes the connection mid-upload
        self.requests: list[str] = []
        self.status = {"upload_state": "idle", "error_reason": "none", "apply_ready": False}
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    server: Board

    def log_message(self, *args) -> None:
        pass

    def handle_one_request(self) -> None:
        super().handle_one_request()
        self.close_connection = True

    def _answer(self, status: int, body: str = "", **headers: str) -> None:
        self.send_response(status)
        for key, value in {**headers, "Content-Length": str(len(body))}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        board = self.server
        board.requests.append(f"GET {self.path}")
        if self.path == "/api/version":
            self._answer(200, f'{{"firmware": "{board.version}", "hw_rev": 1}}')
        elif self.path == "/iap/prepare":
            self._answer(200, '{"ok": true}')
        elif self.path == "/iap/status":
            self._answer(200, json.dumps(board.status))
        elif self.path == "/index.html":
            self._answer(200, "<html>Uploaded</html>")
        else:
            self._answer(404)

    def do_POST(self) -> None:
        board = self.server
        board.requests.append(f"POST {self.path}")
        if not board.accepts:
            board.status.update(upload_state="error", error_reason="begin", ingest_status=6)
            # closing with data unread resets the connection
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.rfile.close()
            self.connection.close()
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/iap/upload":
            self._answer(404)
            return
        board.status.update(upload_state="ready", apply_ready=True)
        self._answer(303, Location="/index.html")


@pytest.fixture
def board():
    server = Board()
    yield server
    server.close()


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "image.bin"
    path.write_bytes(build_image("2.0.0", size=4 * 1024 * 1024))  # more than the connection buffers
    return str(path)


@pytest.fixture
def make_lab(board, tmp_path):
    """A Lab on the dummy target's update profile for the board; ``phases`` replaces keys of its
    phases, other keywords those of the update capability."""
    labs = []

    def make(phases=None, **update) -> Lab:
        root = tmp_path / f"profiles-{len(labs)}"
        for folder in ("benches", "boards", "targets", "apis"):
            (root / folder).mkdir(parents=True)
        dummy = yaml.safe_load((REPO_PROFILES / "targets" / "dummy-device.yaml").read_text())
        spec = {**dummy["capabilities"]["update"], **update}
        for phase, keys in (phases or {}).items():
            spec["phases"][phase] = {**spec["phases"][phase], **keys}
        rest = {**dummy["interfaces"]["rest"], "timeout": 1.0}
        docs = {
            "targets": {"target": TARGET, "board": "dummy-board", "bench": "odd", "api": "dummy-device",
                        "capabilities": {"update": spec}, "interfaces": {"rest": rest, "default": "rest"}},
            "benches": {"bench": "odd", "resources": {
                "dut-net": {"type": "network_endpoint", "host": "127.0.0.1", "port": board.server_port}}},
            "boards": {"board": "dummy-board"},
            "apis": yaml.safe_load((REPO_PROFILES / "apis" / "dummy-device.yaml").read_text()),
        }
        for folder, doc in docs.items():
            (root / folder / "odd.yaml").write_text(yaml.safe_dump(doc))
        labs.append(Lab(root, env={}, state_dir=tmp_path / "state", holder=f"test-{len(labs)}"))
        return labs[-1]

    yield make
    for lab in labs:
        lab.close()


def test_a_connection_that_breaks_is_not_an_unreachable_device(board, image, make_lab):
    """The device takes the connection and breaks it mid-upload: the message says that. Only a
    device that takes no connection is not reachable."""
    board.accepts = False
    lab = make_lab()
    result = lab.device_update(TARGET, image)
    assert result.error["code"] == "update_failed", result.summary
    assert result.error["details"]["failed_phase"] == "upload"
    assert "broke during the request" in result.summary and "not reachable" not in result.summary

    board.close()
    gone = lab.device_call(TARGET, "get_version")
    assert gone.error["code"] == "resource_unavailable" and "device not reachable" in gone.summary


def test_an_upload_answered_with_a_redirect_to_a_page(board, image, make_lab):
    """The upload needs nothing from the answer, so HTML is as good as JSON; not if the profile
    wants something from it, and an error status fails either way."""
    lab = make_lab({"activate": {"path": "/iap/nothing-here"}})
    result = lab.device_update(TARGET, image)
    assert "GET /index.html" in board.requests and board.requests[-1] != "GET /index.html"
    assert result.error["details"]["failed_phase"] == "activate", result.summary  # past upload and verify
    assert "GET /iap/nothing-here returned HTTP 404" in result.summary
    assert lab.release(TARGET).ok

    for upload, reason in (({"expect": {"$.ok": True}}, "answer is not JSON"), ({"path": "/nowhere"}, "HTTP 404")):
        lab = make_lab({"upload": upload})
        result = lab.device_update(TARGET, image)
        assert result.error["details"]["failed_phase"] == "upload" and reason in result.summary, result.summary
        assert lab.release(TARGET).ok
