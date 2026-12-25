"""Fixtures for end-to-end tests: a running dummy device simulator, a Lab and the MCP server
on top of the repo's dummy profiles."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import pytest
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.server import create_server
from embeddedrig.simulators.dummy_device import DummyDeviceSimulator


@pytest.fixture
def sim(request):
    """A running simulator whose app has booted."""
    with DummyDeviceSimulator() as s:
        if driver := request.config.getoption("--console-driver"):
            env = s.env()
            s.env = lambda: {**env, "DUMMY_DEVICE_CONSOLE_DRIVER": driver}
        deadline = time.monotonic() + 3
        while not s.device.running and time.monotonic() < deadline:
            time.sleep(0.01)
        yield s


@pytest.fixture
def env(sim, tmp_path) -> dict[str, str]:
    """Environment the dummy profiles are expanded with; builds go to a temporary directory."""
    return {**sim.env(), "DUMMY_DEVICE_WORKDIR": str(tmp_path / "work")}


@pytest.fixture
def state_dir(tmp_path):
    return tmp_path / "state"


@pytest.fixture
def profiles():
    """Profile root the lab loads; a test module overrides this for variants."""
    return REPO_PROFILES


@pytest.fixture
def lab(profiles, env, state_dir):
    lab = Lab(profiles, env=env, state_dir=state_dir, holder="test-lab")
    yield lab
    lab.close()


@pytest.fixture
def mcp(lab) -> Callable[..., dict[str, Any]]:
    """Call an MCP tool on a server over ``lab`` and return its result dict."""
    server = create_server(lab)

    def call(name: str, **args: Any) -> dict[str, Any]:
        result = asyncio.run(server.call_tool(name, args))
        assert not result.is_error, result
        if result.structured_content is not None:
            return result.structured_content.get("result", result.structured_content)
        return json.loads(result.content[0].text)

    call.server = server  # type: ignore[attr-defined]
    return call
