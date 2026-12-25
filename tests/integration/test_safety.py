"""Dangerous operations (here: erasing the whole flash) need the target profile's safety.allow
and a confirmation: an argument, the CLI's --yes, or the user's answer to an MCP elicitation."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import anyio
import pytest
from helpers import REPO_PROFILES
from mcp import Client, types

from embeddedrig.frontends.mcp_server.server import create_server
from embeddedrig.frontends.pytest_plugin import BenchTarget, OperationFailed

TARGET = "dummy-device"


@pytest.fixture
def profiles(tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    target = root / "targets" / "dummy-device.yaml"
    text = target.read_text()
    assert "safety:\n  allow: []" in text
    target.write_text(text.replace("safety:\n  allow: []", "safety:\n  allow: [flash.erase_all]"))
    return root


def _flash_through_client(lab, answer: str, mode: str = "auto"):
    """Call flash(erase) from an MCP client that answers an elicitation with ``answer``; the
    2026-07-28 protocol by default (input_required round trip), ``legacy`` over a stream with
    a back channel (elicitation/create)."""
    asked: list[str] = []

    async def on_elicit(context, params: types.ElicitRequestParams) -> types.ElicitResult:
        asked.append(params.message)
        content = {"confirm": True} if answer == "accept" else None
        return types.ElicitResult(action=answer, content=content)

    async def scenario():
        async with Client(create_server(lab), elicitation_callback=on_elicit, mode=mode) as client:
            return await client.call_tool("flash", {"target": TARGET, "erase": True})

    return anyio.run(scenario).structured_content, asked


def test_erasing_needs_a_confirmation(mcp, lab, env, state_dir, profiles):
    assert mcp("build", target=TARGET)["ok"]

    # allowed by the profile, but nobody confirmed (this caller can't be asked)
    refused = mcp("flash", target=TARGET, erase=True)
    assert refused["error"]["code"] == "safety_refused"
    assert refused["error"]["details"]["needs_confirmation"] is True
    assert mcp("flash", target=TARGET, erase=True, confirm=True)["ok"]

    # a bench test sees the refusal with its hint
    with pytest.raises(OperationFailed, match=r"\(hint: repeat it with confirm=true"):
        BenchTarget(lab, TARGET).run("flash", erase=True)

    # a client that supports elicitation asks the user; a decline keeps the refusal
    result, asked = _flash_through_client(lab, "accept")
    assert result["ok"], result["summary"]
    assert asked == [f"{TARGET}: erasing the whole flash needs a confirmation. Go ahead?"]
    result, asked = _flash_through_client(lab, "decline")
    assert result["error"]["code"] == "safety_refused" and len(asked) == 1
    result, asked = _flash_through_client(lab, "accept", mode="legacy")
    assert result["ok"], result["summary"]
    assert len(asked) == 1

    # the CLI confirms with --yes
    assert mcp("target_release", target=TARGET)["ok"]
    cli = [str(Path(sys.executable).parent / "embeddedrig"), "--profiles", str(profiles), "flash", TARGET, "--erase"]
    run_env = {**os.environ, **env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}
    refused_cli = subprocess.run(cli, env=run_env, capture_output=True, text=True, timeout=60, check=False)
    assert refused_cli.returncode != 0 and "needs a confirmation" in refused_cli.stdout + refused_cli.stderr
    done = subprocess.run([*cli, "--yes"], env=run_env, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
