"""test_run: a target's bench suite run on the bench through the MCP tool, as an agent would,
and its outcome per test. The suite is the dummy device's example bench suite."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from embeddedrig.simulators.dummy_device.image import build_image

TARGET = "dummy-device"


def images(tmp_path: Path, new: bytes) -> dict[str, str]:
    image, baseline = tmp_path / "new.bin", tmp_path / "baseline.bin"
    image.write_bytes(new)
    baseline.write_bytes(build_image("0.9.0"))
    return {"image": str(image), "baseline": str(baseline)}


def test_suite_passes(mcp, tmp_path):
    assert mcp("device_call", target=TARGET, op="get_version")["ok"]  # the server holds the lease

    result = mcp("test_run", target=TARGET, **images(tmp_path, build_image("2.0.0")))
    assert result["ok"], result["summary"]
    data = result["data"]
    assert (data["passed"], data["failed"], data["error"], data["skipped"]) == (6, 0, 0, 0)
    assert data["tests"][0]["name"] == "test_device_answers"
    names = {t["name"] for t in data["tests"]}
    assert {"test_mode_round_trip[rest]", "test_mode_round_trip[test_api]"} <= names  # one run per interface
    junit = next(a for a in result["artifacts"] if a["name"] == "junit")
    assert Path(urlparse(junit["uri"]).path).is_file()

    # afterwards the server takes the target again
    assert mcp("device_call", target=TARGET, op="get_version")["data"]["result"]["fw"] == "0.9.0"


def test_suite_reports_failures(mcp, tmp_path):
    # a corrupt image under test: the A/B update fails, rejecting it still passes
    corrupt = bytearray(build_image("2.0.0"))
    corrupt[len(corrupt) // 2] ^= 0xFF  # not the last byte, which the suite flips itself
    result = mcp("test_run", target=TARGET, **images(tmp_path, bytes(corrupt)))
    assert result["ok"], result["summary"]
    assert (result["data"]["passed"], result["data"]["failed"]) == (5, 1)
    assert "failed: test_update_to_image_and_back" in result["summary"]
    failed = next(t for t in result["data"]["tests"] if t["outcome"] == "failed")
    assert "update failed in verify" in failed["message"]

    # a filter selects tests; without images, the tests that need them are skipped
    result = mcp("test_run", target=TARGET, filter="answers or flash")
    assert (result["data"]["passed"], result["data"]["skipped"]) == (1, 1)
