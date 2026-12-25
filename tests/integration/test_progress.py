"""Long tools send MCP progress notifications to a client that asks for them."""

from __future__ import annotations

import anyio
from mcp import Client

from embeddedrig.frontends.mcp_server.server import create_server


def test_ensure_state_reports_steps_and_heartbeats(lab):
    lab.progress_interval = 0.05
    reports: list[tuple[float, float | None, str | None]] = []

    async def on_progress(value: float, total: float | None, message: str | None) -> None:
        reports.append((value, total, message))

    async def scenario():
        async with Client(create_server(lab)) as client:
            args = {"target": "dummy-device", "state": "app"}
            return await client.call_tool("ensure_state", args, progress_callback=on_progress)

    result = anyio.run(scenario)
    assert result.structured_content["ok"], result

    values = [v for v, _, _ in reports]
    assert values == sorted(values) and len(set(values)) == len(values)  # strictly increasing
    assert {t for _, t, _ in reports} == {5}
    messages = [m for _, _, m in reports]
    for i, step in enumerate(["build", "flash.ensure_image", "reset.hard", "console.expect", "device.wait"], 1):
        assert f"dummy-device: app step {i}/5: {step}" in messages
    assert any(m.startswith("dummy-device: app step 1/5: build (") for m in messages)  # heartbeat
    assert messages[-1] == "dummy-device: in state 'app'" and values[-1] == 5
