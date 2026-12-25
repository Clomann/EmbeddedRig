"""The dummy target's console through the factory-selected serial console backend."""

from __future__ import annotations

import pytest

from embeddedrig.core.errors import ExpectMismatch, InvalidArgument


@pytest.fixture
def console(lab):
    target = lab.targets.get("dummy-device")
    spec = target.profile.capabilities["console"]
    _, resource = target.resource(spec.resource)
    con = lab.factory.create(
        "backends",
        kind="console",
        driver=spec.driver,
        config={**spec.params, "resource": resource.model_dump()},
        resource_type=resource.type,
    )
    yield con
    con.close()


def test_boot_log_shell_and_cursors(console, sim):
    start = console.cursor
    sim.device.reset("hard")
    m = console.expect(r"ready \(fw (?P<fw>\S+)\)", timeout=3, since=start)
    assert m.groups["fw"] == "0.9.0"

    console.send("version\r")
    assert console.expect(r"fw=(\S+) hw=(\d)", timeout=2).groups == {"1": "0.9.0", "2": "1"}

    chunk = console.read(since=start)
    assert "[boot] dummy bootloader" in chunk.text and chunk.end == console.cursor
    assert console.read(since=chunk.end).text == ""

    # the previous match is consumed: the same boot banner is not found again
    with pytest.raises(ExpectMismatch) as exc:
        console.expect(r"dummy-device ready", timeout=0.3)
    assert exc.value.details["tail"].endswith("> ")  # output after the previous match
    with pytest.raises(InvalidArgument):
        console.expect("(", timeout=0.1)
