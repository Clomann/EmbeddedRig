"""Smoke test on a real board: is the bench there, does the device answer, and do flashing, the
console and a power cut work on it? For any target profile; a step the target has no capability
for is skipped. The first two tests only read; the others flash, reset and cut the power:

    pytest tests/hardware --run-hardware --embeddedrig-profiles DIR --embeddedrig-target NAME \\
        [--embeddedrig-image IMAGE] [-k "bench or answers"]
"""

from __future__ import annotations

import time

import pytest

from embeddedrig.frontends.pytest_plugin import OperationFailed

pytestmark = pytest.mark.hardware

BOOT_S = 60.0


@pytest.fixture
def described(target) -> dict:
    return target.describe()


@pytest.fixture
def read_op(described) -> str:
    """A device API read without arguments, to ask whether the device is up."""
    ops = [o["name"] for o in described["operations"] if o["kind"] == "read" and not o["args"].get("required")]
    if not ops:
        pytest.skip("the target's API has no read without arguments")
    return ops[0]


def needs(described: dict, kind: str) -> dict:
    capability = described["capabilities"].get(kind)
    if capability is None:
        pytest.skip(f"the target has no {kind} capability")
    assert capability["selected"], capability
    return capability


def test_bench_is_complete(target, described):
    resources = target.lab.bench_status(described["bench"]).data["benches"][described["bench"]]
    used = {c.get("resource") for c in described["capabilities"].values()}
    used |= {i["resource"] for i in described["interfaces"].values()}
    missing = {n: r for n, r in resources.items() if n in used and r["status"] not in ("ok", "off")}
    assert not missing, missing


def test_device_answers_every_read(target, described, read_op):
    for op in described["operations"]:
        if op["kind"] == "read" and not op["args"].get("required"):
            for via in op["interfaces"]:
                target.call(op["name"], via=via)


def test_flash_and_boot(target, described, read_op, image):
    needs(described, "flash")
    target.flash(image)  # verifies what it wrote
    target.reset()
    assert target.wait_for(read_op, timeout_s=BOOT_S) is not None


def test_console_shows_the_boot(target, described):
    needs(described, "console")
    target.reset()
    assert target.run("console_expect", pattern=r"\S.*\n", timeout_s=10.0)


def test_power_cut_and_cold_boot(target, described, read_op):
    needs(described, "power")
    target.wait_for(read_op, timeout_s=BOOT_S)
    target.power("off")
    try:
        time.sleep(1)
        with pytest.raises(OperationFailed):  # it is really off, not only the outlet's word for it
            target.call(read_op, timeout_s=2.0)
    finally:
        target.power("on")
    target.wait_for(read_op, timeout_s=BOOT_S)
