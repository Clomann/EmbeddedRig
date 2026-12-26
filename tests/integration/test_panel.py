"""The control panel drives a real server over streamable HTTP, like on the lab host: forms
from the tool schemas, configuration from the resources, journal and console while it runs."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time

import pytest
from helpers import REPO_PROFILES

from embeddedrig_panel.app import Panel
from embeddedrig_panel.client import PanelClient
from embeddedrig_panel.schema import fields, parse


@pytest.fixture
def server_url(env, state_dir, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    environ = {**os.environ, **env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}
    log = open(tmp_path / "server.log", "w")  # noqa: SIM115 - closed below
    cmd = [sys.executable, "-m", "embeddedrig.frontends.cli.main", "--profiles", str(REPO_PROFILES)]
    cmd += ["serve", "--transport", "streamable-http", "--port", str(port)]
    proc = subprocess.Popen(cmd, env=environ, stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError((tmp_path / "server.log").read_text()) from None
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        proc.wait(5)
        log.close()


def test_client_builds_forms_and_calls_tools(server_url):
    async def scenario():
        async with PanelClient(server_url) as client:
            tools = {t.name: t for t in await client.tools()}
            assert tools["target_list"].read_only and not tools["flash"].read_only

            flash = {f.name: f for f in fields(tools["flash"].schema)}
            assert flash["target"].required and flash["target"].kind == "string"
            assert flash["erase"].kind == "boolean" and flash["erase"].default is False
            assert flash["image"].kind == "string" and not flash["image"].required
            call = {f.name: f for f in fields(tools["device_call"].schema)}
            assert call["args"].kind == "json" and parse(call["args"], '{"mode": 2}') == {"mode": 2}

            out = await client.call("target_describe", {"target": "dummy-device"})
            assert out["ok"] and out["data"]["capabilities"]["flash"]["selected"] == "dummy"
            missing = await client.call("target_describe", {"target": "nope"})
            assert missing["ok"] is False and missing["error"]["code"] == "unknown_target"

            profiles = await client.resource("embeddedrig://profiles")
            assert profiles["data"]["targets"]["dummy-device"]["source"] == "targets/dummy-device.yaml"

    asyncio.run(scenario())


def test_panel_runs_a_tool_and_shows_journal_and_console(server_url):
    async def wait_for(pilot, condition, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, "timed out"
            await pilot.pause(0.1)

    async def scenario():
        app = Panel(server_url)
        async with app.run_test(size=(160, 50)) as pilot:
            await asyncio.wait_for(app.connected.wait(), 10)
            assert app.target == "dummy-device"
            assert "board: dummy-board" in app.query_one("#resolved").content.code
            assert "${DUMMY_DEVICE_WORKDIR:-.}" in app.query_one("#raw").content.code  # the file

            app.query_one("#tabs").active = "tab-run"
            app.query_one("#tool").value = "ensure_state"
            await wait_for(pilot, lambda: bool(app.query("#arg-state")))
            assert app.query_one("#arg-target").value == "dummy-device"  # prefilled
            app.query_one("#arg-state").value = "app"
            await pilot.press("ctrl+r")
            await wait_for(pilot, lambda: any("in state 'app'" in line.text for line in app.query_one("#output").lines))

            # observers: the journal has the call, the console the boot log, the lease is the server's
            journal = app.query_one("#journal")
            await wait_for(pilot, lambda: journal.row_count >= 1)
            assert journal.get_row_at(journal.row_count - 1)[2] == "ensure_state"
            app.query_one("#tabs").active = "tab-console"  # a log renders once it is visible
            console = app.query_one("#console")
            await wait_for(pilot, lambda: any("dummy-device ready" in line.text for line in console.lines))
            leases = app.query_one("#leases")
            await wait_for(pilot, lambda: leases.row_count > 0 and leases.get_row_at(0)[4] == "yes")

    asyncio.run(scenario())
