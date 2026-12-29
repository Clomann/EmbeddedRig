"""Bench tests for the dummy device, shaped like a real target's suite (the CAN sniffer's has
the same tests): first read-only checks, then updates and flashing, which leave the device on
the baseline image. EmbeddedRig's own tests run this suite against the simulator.

    pytest examples/bench/dummy-device --embeddedrig-target dummy-device \\
        --embeddedrig-image new.bin --embeddedrig-baseline baseline.bin
"""

from __future__ import annotations

import pytest

from embeddedrig.frontends.pytest_plugin import OperationFailed


def version(target) -> str:
    return target.call("get_version")["fw"]


def test_device_answers(target):
    assert version(target)
    assert target.call("get_status")["mode"] == "idle"


@pytest.mark.embeddedrig_ops("set_mode", "get_status")
def test_mode_round_trip(target, via):
    """Runs once per interface that binds both operations (REST and the serial test API)."""
    try:
        target.call("set_mode", via=via, mode="measure")
        assert target.call("get_status", via=via)["mode"] == "measure"
    finally:
        target.call("set_mode", via=via, mode="idle")  # updates are refused while measuring
    assert target.call("get_status", via=via)["mode"] == "idle"


def test_update_to_image_and_back(target, image, baseline_image):
    """A/B: update to the image under test, then back to the baseline."""
    to = target.update(image)
    assert to["new_version"] == target.image_info(image)["version"]

    back = target.update(baseline_image)
    assert back["old_version"] == to["new_version"]
    assert back["new_version"] == target.image_info(baseline_image)["version"]


def test_update_rejects_corrupt_image(target, image, tmp_path):
    before = version(target)
    corrupt = bytearray(image.read_bytes())
    corrupt[-1] ^= 0xFF
    path = tmp_path / f"corrupt-{image.name}"
    path.write_bytes(bytes(corrupt))

    with pytest.raises(OperationFailed) as failed:
        target.update(path)
    assert failed.value.details["failed_phase"] == "verify"
    assert version(target) == before


def test_flash_baseline_and_boot(target, baseline_image):
    """The way back when an update leaves the device broken: flash through the probe."""
    expected = target.image_info(baseline_image)["version"]
    target.flash(baseline_image)
    target.reset()
    assert target.wait_for("get_version", timeout_s=10)["fw"] == expected
