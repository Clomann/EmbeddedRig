"""Observing the bench through MCP resources while it is in use: profiles, leases, the journal
of every process and the console, without taking a lease or moving a cursor."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab


def read(mcp, uri: str) -> dict[str, Any]:
    contents = list(asyncio.run(mcp.server.read_resource(uri)))
    return json.loads(contents[0].content)


def test_resources_show_the_bench_without_touching_it(mcp, sim, env, state_dir):
    profiles = read(mcp, "embeddedrig://profiles")["data"]
    target = profiles["targets"]["dummy-device"]
    assert target["source"] == "targets/dummy-device.yaml"
    assert profiles["benches"]["dummy"]["profile"]["resources"]["uart-con"]["path"] == sim.env()[
        "DUMMY_DEVICE_CONSOLE_PTY"
    ]  # resolved: ${VAR} expanded
    assert profiles["errors"] == [] and profiles["target_problems"] == {}

    # observing takes nothing: no lease, no journal entry, no open console
    assert read(mcp, "embeddedrig://leases")["data"]["targets"] == {
        "dummy-device": None, "dummy-firmware-renode": None, "zephyr-shell-renode": None}
    assert read(mcp, "embeddedrig://journal")["data"]["entries"] == []
    assert read(mcp, "embeddedrig://dummy-device/console")["data"]["open"] is False

    assert mcp("ensure_state", target="dummy-device", state="app")["ok"]
    leases = read(mcp, "embeddedrig://leases")["data"]
    assert leases["targets"]["dummy-device"]["holder"] == "test-lab"
    assert leases["resources"]["dummy/probe"]["held_here"] is True
    assert leases["resources"]["dummy/scope"] is None

    # the console resource shows the boot log but leaves console_read's cursor alone
    peek = read(mcp, "embeddedrig://dummy-device/console")["data"]
    assert peek["open"] and "dummy-device ready" in peek["text"]
    assert "dummy-device ready" in mcp("console_read", target="dummy-device")["data"]["text"]
    mcp("console_send", target="dummy-device", data="version")
    mcp("console_expect", target="dummy-device", pattern=r"fw=1\.0\.0")
    tail = read(mcp, f"embeddedrig://dummy-device/console?since={peek['end']}")["data"]
    assert "fw=1.0.0" in tail["text"] and "dummy-device ready" not in tail["text"]

    # the journal has the calls (not ensure_state's inner steps), also from other processes
    mcp("target_release", target="dummy-device")
    other = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="cli")
    try:
        assert other.reset("dummy-device").ok
    finally:
        other.close()
    journal = read(mcp, "embeddedrig://journal")["data"]
    ops = [(e["holder"], e["op"]) for e in journal["entries"]]
    assert ops == [
        ("test-lab", "ensure_state"),
        ("test-lab", "console_read"),
        ("test-lab", "console_send"),
        ("test-lab", "console_expect"),
        ("test-lab", "release"),
        ("cli", "reset"),
    ]
    first = journal["entries"][0]
    assert first["args"] == {"state": "app", "force": False} and first["ok"] is True
    assert first["target"] == "dummy-device" and first["duration_s"] > 0

    # paging: entries after a cursor only
    page = read(mcp, f"embeddedrig://journal?since={journal['entries'][3]['cursor']}")["data"]
    assert [e["op"] for e in page["entries"]] == ["release", "reset"]
    assert page["end"] == journal["end"]
