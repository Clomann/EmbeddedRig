"""The MCP server exposes the discovery tools over the dummy profiles."""

import asyncio
import json
import pathlib

import pytest

from embedmcp.core.host import HostContext
from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.server import create_server

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[2] / "profiles"


@pytest.fixture
def server():
    return create_server(Lab(REPO_PROFILES, ctx=HostContext(os="darwin"), env={}))


def call(server, name, **args):
    result = asyncio.run(server.call_tool(name, args))
    assert not result.is_error, result
    if result.structured_content is not None:
        return result.structured_content.get("result", result.structured_content)
    return json.loads(result.content[0].text)


def test_lists_discovery_tools(server):
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert {"target_list", "target_describe", "bench_status"} <= set(tools)
    assert tools["target_list"].annotations.read_only_hint is True


def test_target_list_and_describe(server):
    listing = call(server, "target_list")
    assert listing["ok"] and listing["data"]["targets"][0]["name"] == "dummy-device"
    described = call(server, "target_describe", target="dummy-device")
    assert described["data"]["capabilities"]["flash"]["selected"] == "dummy"


def test_unknown_target_returns_structured_error(server):
    out = call(server, "target_describe", target="nope")
    assert out["ok"] is False and out["error"]["code"] == "unknown_target"


def test_bench_status(server):
    out = call(server, "bench_status", bench="dummy")
    assert out["data"]["benches"]["dummy"]["probe"]["status"] == "ok"
