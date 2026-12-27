"""Updates of a device whose HTTP server answers in ways a real board's does: it takes the image
and redirects to a web page, restarts before its answer to ``apply`` is out, or refuses an image
by closing the connection. The simulator answers in JSON throughout, so the device here is a small
HTTP server of the test, with the dummy target's update profile."""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.device.updaters import step_updater
from embeddedrig.simulators.dummy_device.image import build_image

TARGET = "odd-device"


class Board(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.version = "1.0.0"
        self.accepts = True  # False: it refuses the image and closes the connection mid-upload
        self.applies = True  # False: it refuses to install the image
        self.down_s = 0.0  # how long it is down after ``apply``
        self.up_at = 0.0
        self.clock: float | None = None  # its speed: the board answers ``apply``, and requests from
        # its down time once it is up again, but late, as when TCP sends them again
        self.booted = time.monotonic()
        self.leaves = False  # True: it stops listening once the image is verified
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
        if (left := board.up_at - time.monotonic()) > 0:
            time.sleep(left)  # down: no answer
            if board.clock is None:
                return
            time.sleep(0.5)
        if self.path == "/api/version":
            self._answer(200, f'{{"firmware": "{board.version}", "hw_rev": 1}}')
        elif self.path == "/api/status":
            uptime = int((time.monotonic() - board.booted) * (board.clock or 1))
            self._answer(200, json.dumps({"mode": "idle", "uptime_s": uptime, "temp_c": 21, "hum_pct": 40}))
        elif self.path == "/iap/prepare":
            self._answer(200, '{"ok": true}')
        elif self.path == "/iap/apply":
            self._apply()
        elif self.path == "/iap/status":
            if board.leaves:
                board.close()
            self._answer(200, json.dumps(board.status))
        elif self.path == "/index.html":
            self._answer(200, "<html>Uploaded</html>")
        else:
            self._answer(404)

    def _apply(self) -> None:
        board = self.server
        if not board.applies or not board.status["apply_ready"]:
            reason = "image_not_verified" if board.applies else "logger_running"
            self._answer(200, json.dumps({"ok": False, "reason": reason}))
            return
        if board.clock is not None:
            self._answer(200, '{"ok": true}')
        else:
            self.send_response(200)
            self.end_headers()  # the header is out, then the board resets: no body, and nobody hangs up
        board.version = "2.0.0"
        board.status.update(upload_state="idle", apply_ready=False)
        board.booted = board.up_at = time.monotonic() + board.down_s
        if board.clock is None:
            time.sleep(3)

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
        docs["apis"]["operations"]["apply"] = {
            "kind": "command", "bindings": {"rest": {"method": "GET", "path": "/iap/apply"}}}
        for folder, doc in docs.items():
            (root / folder / "odd.yaml").write_text(yaml.safe_dump(doc))
        labs.append(Lab(root, env={}, state_dir=tmp_path / "state", holder=f"test-{len(labs)}"))
        return labs[-1]

    yield make
    for lab in labs:
        lab.close()


def test_an_image_refused_by_closing_the_connection(board, image, make_lab):
    """The device takes the connection and breaks it mid-upload: the message says that, and why,
    as the device's update state gives it. Only a device that takes no connection is not reachable."""
    board.accepts = False
    lab = make_lab(status={"method": "GET", "path": "/iap/status", "reason": "$.error_reason"})
    result = lab.device_update(TARGET, image)
    assert result.error["code"] == "update_failed", result.summary
    assert result.error["details"]["failed_phase"] == "upload"
    assert "broke during the request" in result.summary and "not reachable" not in result.summary
    assert result.summary.endswith("; the device reports: begin")
    assert result.error["details"]["device_state"]["ingest_status"] == 6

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


@pytest.mark.parametrize("activate", [{"timeout": 0.5}, {"op": "apply"}], ids=["request", "operation"])
@pytest.mark.parametrize(("down_s", "before"), [(1.8, "1.0.0"), (0.2, "1.0.0"), (0.2, "2.0.0")])
def test_a_restart_before_the_answer_to_activate(board, image, make_lab, monkeypatch, activate, down_s, before):
    """The board resets once the header of its answer is out. The update goes on: it sees the
    board down, or, back before the answer was given up, gives it a while to go down. The request
    isn't repeated, which the restarted board would refuse. Only a new version proves a restart
    nobody saw."""
    monkeypatch.setattr(step_updater, "RESTART_WAIT_S", 1.2)
    board.down_s, board.version = down_s, before
    result = make_lab({"activate": activate}).device_update(TARGET, image, "2.0.0")
    assert result.ok, result.summary
    assert (result.data["old_version"], result.data["new_version"]) == (before, "2.0.0")
    assert board.requests.count("GET /iap/apply") == 1
    unproven = "activate got no answer, and nothing shows that the device restarted"
    assert (unproven in result.warnings) is (before == "2.0.0"), result.warnings


def test_activate_that_did_not_restart_the_device(board, image, make_lab):
    """A refusal still fails, and so does a request that never reached the device."""
    board.applies = False
    lab = make_lab({"upload": {"progress": None}})  # so that only ``verify`` reads the status
    refused = lab.device_update(TARGET, image)
    assert refused.error["details"]["reason"] == "activate refused: logger_running", refused.summary

    board.applies = board.leaves = True
    gone = lab.device_update(TARGET, image)
    assert gone.error["details"]["failed_phase"] == "activate", gone.summary
    assert "device not reachable" in gone.summary


def test_a_restart_seen_only_by_a_late_answer(board, image, make_lab):
    """The poll during a short restart is answered seconds of the device's time after the boot, as in
    Renode, whose clock runs fast then: the uptime still shows that it restarted."""
    board.clock, board.down_s, board.booted = 8.0, 0.2, time.monotonic()
    lab = make_lab({"reconnect": {"op": "get_status", "uptime": "$.uptime_s", "interval": 0.1, "timeout": 5}})
    done = lab.device_update(TARGET, image)
    assert done.ok, done.summary


def test_an_image_of_the_wrong_size_is_not_sent(board, image, make_lab, monkeypatch):
    """The build's other image starts with the same bytes; only its size tells it apart."""
    size = Path(image).stat().st_size
    hint = "the update image is *-padded.bin"
    for check, expected in (({"size": size + 1}, f"expected {size + 1} bytes, it has {size}"),
                            ({"multiple_of": 4096}, f"expected a multiple of 4096 bytes, it has {size}")):
        lab = make_lab(image_check=[{"hex": "44554d4d59465700", **check, "hint": hint}])
        refused = lab.device_update(TARGET, image)
        assert refused.error["code"] == "invalid_argument"
        assert refused.summary.endswith(f"is not an image for this target: {expected} ({hint})"), refused.summary
        assert lab.release(TARGET).ok
    assert board.requests == []

    monkeypatch.setattr(step_updater, "RESTART_WAIT_S", 0.5)
    lab = make_lab({"activate": {"timeout": 0.5}}, image_check=[{"size": size, "multiple_of": 2}])
    assert lab.device_update(TARGET, image).ok
