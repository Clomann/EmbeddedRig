"""Software update through the device's own update path: REST + IAP on the dummy device,
whose endpoints are shaped like the CAN sniffer's. Before/after A/B, and the ways it fails."""

from __future__ import annotations

import socket
import threading
import time

import anyio
from helpers import REPO_PROFILES
from mcp import Client

from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.server import create_server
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


def test_update_takes_the_expected_version_from_the_image(mcp, tmp_path):
    image = tmp_path / "image.bin"
    image.write_bytes(build_image("1.3.0"))
    assert mcp("image_info", target=TARGET, image=str(image))["data"]["version"] == "1.3.0"

    result = mcp("device_update", target=TARGET, image=str(image))
    assert result["ok"], result["summary"]
    assert result["data"]["expected_version"] == result["data"]["new_version"] == "1.3.0"
    assert not result["warnings"]


def test_update_reports_upload_progress(sim, env, tmp_path):
    """Upload progress is what the device says it has received, polled while the upload runs
    (slowed down here by a proxy, like a slow link)."""
    proxy = Proxy(sim.rest.port, delay_s=0.005)
    lab = Lab(REPO_PROFILES, env={**env, "DUMMY_DEVICE_HTTP_PORT": str(proxy.port)}, state_dir=tmp_path / "state")
    image = tmp_path / "big.bin"
    image.write_bytes(build_image("1.2.0", size=128 * 1024))
    kib = image.stat().st_size // 1024
    reports: list[tuple[float, str | None]] = []

    async def on_progress(value: float, total: float | None, message: str | None) -> None:
        reports.append((value, message))

    async def scenario():
        async with Client(create_server(lab)) as client:
            args = {"target": TARGET, "image": str(image), "version": "1.2.0"}
            return await client.call_tool("device_update", args, progress_callback=on_progress)

    try:
        result = anyio.run(scenario)
    finally:
        lab.close()
        proxy.close()
    assert result.structured_content["ok"], result
    values = [v for v, _ in reports]
    assert values == sorted(values) and len(set(values)) == len(values)  # strictly increasing
    upload = [m for _, m in reports if m and m.startswith("dummy-device: upload ") and "KiB" in m]
    assert len(upload) >= 3 and all(m.endswith(f"/{kib} KiB received") for m in upload), upload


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
    proxy = Proxy(sim.rest.port, limit=4096)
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


class Proxy:
    """TCP proxy to a local port, standing in for a poor link: it cuts a connection once the
    client sent more than ``limit`` bytes on it, and waits ``delay_s`` per KiB the client sends."""

    def __init__(self, port: int, limit: int | None = None, delay_s: float = 0.0) -> None:
        self.target, self.limit, self.delay_s = port, limit, delay_s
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
            threading.Thread(target=self._pump, args=(client, upstream, self.limit, self.delay_s), daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client, None, 0.0), daemon=True).start()

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket, limit: int | None, delay_s: float) -> None:
        sent = 0
        try:
            while data := src.recv(1024):
                if limit is not None and sent + len(data) > limit:
                    dst.sendall(data[: limit - sent])
                    break
                dst.sendall(data)
                sent += len(data)
                time.sleep(delay_s)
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
