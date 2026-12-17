"""Fixtures for end-to-end tests: a running dummy device simulator, a Lab and the MCP server
on top of the repo's dummy profiles."""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Callable
from typing import Any

import pytest

from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.server import create_server
from embedmcp.simulators.dummy_device import DummyDeviceSimulator

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[2] / "profiles"


@pytest.fixture
def sim():
    with DummyDeviceSimulator() as s:
        yield s


@pytest.fixture
def env(sim, tmp_path) -> dict[str, str]:
    """Environment the dummy profiles are expanded with; builds go to a temporary directory."""
    return {**sim.env(), "DUMMY_DEVICE_WORKDIR": str(tmp_path / "work")}


@pytest.fixture
def lab(env):
    return Lab(REPO_PROFILES, env=env)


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
