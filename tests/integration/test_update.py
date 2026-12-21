"""Software update through the device's own update path: REST + IAP on the dummy device,
whose endpoints are shaped like the CAN sniffer's. Before/after A/B, and the ways it fails."""

from __future__ import annotations

import socket
import threading
import time

from helpers import REPO_PROFILES

from embedmcp.core.lab import Lab
from embedmcp.simulators.dummy_device.image import build_image

TARGET = "dummy-device"


def version(mcp, via: str = "rest") -> str:
    result = mcp("device_call", target=TARGET, op="get_version", via=via)
    assert result["ok"], result["summary"]
    return result["data"]["result"]["fw"]


def test_update_and_compare(mcp):
    assert version(mcp) == "0.9.0"
    assert mcp("build", target=TARGET, variant="v2")["ok"]

    result = mcp("device_update", target=TARGET, version="2.0.0")
    assert result["ok"], result["summary"]
    data = result["data"]
    assert (data["old_version"], data["new_version"]) == ("0.9.0", "2.0.0")
    assert list(data["phases_s"]) == ["prepare", "upload", "verify", "activate", "reconnect", "check"]

    # after the update both interfaces report the new version
    assert version(mcp, "rest") == version(mcp, "test_api") == "2.0.0"
    status = mcp("update_status", target=TARGET)
    assert status["data"]["version"] == "2.0.0"
    assert status["data"]["state"]["upload_state"] == "idle"


def test_update_failures(mcp, tmp_path):
    def update(data: bytes, **args):
        path = tmp_path / f"image-{time.monotonic_ns()}.bin"
        path.write_bytes(data)
        return mcp("device_update", target=TARGET, image=str(path), **args)

    good = build_image("1.1.0")

    # not an image for this target: refused before anything is sent
    result = update(b"\x3d\xb8\xf3\x96" + good[4:])
    assert result["error"]["code"] == "invalid_argument"
    assert "not an image for this target" in result["summary"]

    # a corrupt image: the device rejects it while verifying
    corrupt = bytearray(good)
    corrupt[-1] ^= 0xFF
    result = update(bytes(corrupt))
    assert result["error"]["code"] == "update_failed"
    assert result["error"]["details"]["failed_phase"] == "verify"
    assert result["error"]["details"]["reason"] == "verify failed: verify"

    # the device refuses while it measures (the sniffer: while its logger runs)
    assert mcp("device_call", target=TARGET, op="set_mode", args={"mode": "measure"})["ok"]
    result = update(good)
    assert result["error"]["details"]["failed_phase"] == "prepare"
    assert result["error"]["details"]["reason"] == "prepare refused: logger_running"
    assert mcp("device_call", target=TARGET, op="set_mode", args={"mode": "idle"})["ok"]
    assert version(mcp) == "0.9.0"

    # the device runs another version than the one expected
    result = update(good, version="1.2.0")
    assert result["error"]["details"]["failed_phase"] == "check"
    assert result["error"]["details"]["reason"] == "the device runs 1.1.0, expected 1.2.0"


def test_connection_drops_during_upload(sim, env, tmp_path):
    proxy = CuttingProxy(sim.rest.port, limit=4096)
    lab = Lab(REPO_PROFILES, env={**env, "DUMMY_DEVICE_HTTP_PORT": str(proxy.port)}, state_dir=tmp_path / "state")
    try:
        image = tmp_path / "image.bin"
        image.write_bytes(build_image("1.1.0"))
        result = lab.device_update(TARGET, str(image), "1.1.0")
        assert result.error is not None and result.error["details"]["failed_phase"] == "upload", result.summary

        deadline = time.monotonic() + 2
        while (state := lab.update_status(TARGET).data["state"])["upload_state"] != "error":
            assert time.monotonic() < deadline, state
            time.sleep(0.05)
        assert state["error_reason"] == "incomplete"
        assert lab.update_status(TARGET).data["version"] == "0.9.0"
    finally:
        lab.close()
        proxy.close()


class CuttingProxy:
    """TCP proxy to a local port that cuts a connection once the client sent more than
    ``limit`` bytes on it, like a link that drops in the middle of an upload."""

    def __init__(self, port: int, limit: int) -> None:
        self.target, self.limit = port, limit
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            upstream = socket.create_connection(("127.0.0.1", self.target))
            threading.Thread(target=self._pump, args=(client, upstream, self.limit), daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client, None), daemon=True).start()

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket, limit: int | None) -> None:
        sent = 0
        try:
            while data := src.recv(1024):
                if limit is not None and sent + len(data) > limit:
                    dst.sendall(data[: limit - sent])
                    break
                dst.sendall(data)
                sent += len(data)
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def close(self) -> None:
        self.server.close()
