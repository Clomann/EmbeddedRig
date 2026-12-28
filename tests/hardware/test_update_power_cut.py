"""Does a board survive that its power goes in the middle of an update? For any target with ``update``
and ``power``. Each case CUTS THE POWER during an update, then checks that the board comes back and
takes a complete update:

    pytest tests/hardware/test_update_power_cut.py --run-hardware --run-power-cuts --embeddedrig-profiles DIR \\
        --embeddedrig-target NAME --embeddedrig-image UPDATE_IMAGE

The board ends on UPDATE_IMAGE. Have the way back at hand, such as an image for the probe: a bootloader
that can't take up an interrupted copy leaves the board without a firmware.
"""

from __future__ import annotations

import threading
import time

import pytest

from embeddedrig.device.updaters.base import PHASES

pytestmark = [pytest.mark.hardware, pytest.mark.power_cuts]  # needs both options

BOOT_S = 120.0
UPLOAD, RECONNECT = PHASES.index("upload"), PHASES.index("reconnect")


class Update(threading.Thread):
    """An update that runs while the test cuts the power."""

    def __init__(self, target, image) -> None:
        super().__init__(daemon=True)
        self.target, self.image, self.result = target, image, None
        self.value, self.moved = 0.0, threading.Condition()

    def run(self) -> None:
        try:
            self.result = self.target.lab.device_update(self.target.name, str(self.image), progress=self._progress)
        finally:
            self._progress(float(len(PHASES)))

    def _progress(self, value: float, total: float | None = None, message: str | None = None) -> None:
        with self.moved:
            self.value = max(self.value, value)
            self.moved.notify_all()

    def wait_for(self, value: float, before: float, timeout: float) -> None:
        with self.moved:
            assert self.moved.wait_for(lambda: self.value >= value, timeout), f"the update stays at {self.value:.2f}"
            assert self.value < before, f"the update was past {before:g} already ({self.value:.2f}): {self.result}"

    def outcome(self):
        self.join(600)  # its own timeouts are shorter
        assert not self.is_alive(), "the update did not end"
        return self.result


@pytest.fixture
def before(target):
    """The version that runs before; skips a target that has no update or no power switch."""
    capabilities = target.describe()["capabilities"]
    if missing := {"update", "power"} - set(capabilities):
        pytest.skip(f"the target has no {' and no '.join(sorted(missing))} capability")
    return target.update_status()["version"]


def cut_power(target) -> None:
    target.power("off")
    try:
        time.sleep(1)
    finally:
        target.power("on")


def came_back(target) -> str | None:
    """The version, once the device answers again."""
    end = time.monotonic() + BOOT_S
    while True:
        status = target.lab.update_status(target.name)
        if status.ok or time.monotonic() >= end:
            assert status.ok, status.summary
            return status.data["version"]
        time.sleep(1)


def test_cut_during_the_upload(target, image, before):
    """The update fails and says in which phase, the old version runs, and the next update succeeds."""
    update = Update(target, image)
    update.start()
    try:
        update.wait_for(UPLOAD + 0.2, before=UPLOAD + 0.95, timeout=120)
        cut_power(target)
    finally:
        failed = update.outcome()
    assert not failed.ok and failed.error["details"]["failed_phase"] == "upload", failed
    assert came_back(target) == before
    target.update(image)


@pytest.mark.parametrize("after_s", [0.0, 3.0])
def test_cut_while_the_bootloader_works(target, image, before, after_s):
    """The power goes while the bootloader checks and copies the new image: it starts again at the next
    boot, and the new version runs. Two moments, as each board copies at its own pace."""
    update = Update(target, image)
    update.start()
    try:
        update.wait_for(RECONNECT, before=RECONNECT + 1, timeout=300)  # the device was told to restart
        time.sleep(after_s)
        cut_power(target)
    finally:
        done = update.outcome()
    assert done.ok, done
    assert came_back(target) == done.data["new_version"]
