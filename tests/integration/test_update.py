"""Software update through the device's own update path: REST + IAP on the dummy device,
whose endpoints are shaped like the CAN sniffer's. Before/after A/B, and the ways it fails."""

from __future__ import annotations

import shutil
import time

import anyio
from helpers import REPO_PROFILES, Proxy
from mcp import Client

from embeddedrig.core.lab import Lab
from embeddedrig.device.updaters import step_updater
from embeddedrig.frontends.mcp_server.server import create_server
from embeddedrig.simulators.dummy_device.image import build_image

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

    # to the version it runs: the check can't tell that from an image the device rejected
    again = mcp("device_update", target=TARGET, image=str(image))
    assert again["ok"] and again["data"]["old_version"] == again["data"]["new_version"] == "1.3.0"
    assert len(again["warnings"]) == 1
    assert again["warnings"][0].startswith("the device ran 1.3.0 before too: an image its bootloader rejected")


def test_update_sees_a_restart_quicker_than_its_poll(sim, env, tmp_path, monkeypatch):
    """A restart between two polls of the reconnect (1 s apart here, the device down for 0.3 s)
    still counts: the device's uptime went down. The device just booted, so the update waits
    until its uptime can go down."""
    monkeypatch.setattr(step_updater, "UPTIME_FLOOR", 2)  # shorter, as the simulator answers at once
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    target = root / "targets" / f"{TARGET}.yaml"
    text = target.read_text()
    reconnect = "reconnect: { op: get_version, down_first: true, interval: 0.1, timeout: 10 }"
    assert reconnect in text
    target.write_text(text.replace(
        reconnect, "reconnect: { op: get_status, down_first: true, uptime: $.uptime_s, interval: 1.0, timeout: 5 }"
    ))
    lab = Lab(root, env=env, state_dir=tmp_path / "state")
    try:
        image = tmp_path / "image.bin"
        image.write_bytes(build_image("1.3.0"))
        sim.device.reset("hard")  # opening the lab may have taken a while
        assert lab.device_wait(TARGET, "get_status", via="rest", interval_s=0.05).ok
        result = lab.device_update(TARGET, image=str(image))
        assert result.ok, result.summary
        assert result.data["new_version"] == "1.3.0"
        assert result.data["phases_s"]["reconnect"] < 3
        assert result.data["phases_s"]["activate"] > 1  # it waited for an uptime a restart shows in
    finally:
        lab.close()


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

