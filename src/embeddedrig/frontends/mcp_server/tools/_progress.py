"""Run a blocking Lab call off the event loop and forward its progress as MCP notifications."""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Callable
from typing import Any

import anyio.to_thread
from mcp.server.mcpserver import Context

from embeddedrig.core.results import Result


async def with_progress(ctx: Context, call: Callable[..., Result], *args: Any) -> dict[str, Any]:
    """``call(*args, progress=...)`` in a worker thread; reports go to the calling client."""
    loop = asyncio.get_running_loop()
    try:
        ctx.request_context  # noqa: B018 - raises outside a client request
    except ValueError:
        return (await anyio.to_thread.run_sync(lambda: call(*args))).to_dict()

    def progress(value: float, total: float | None, message: str | None) -> None:
        future = asyncio.run_coroutine_threadsafe(ctx.report_progress(value, total, message), loop)
        try:
            future.result(timeout=2)  # keeps reports in order and before the result
        except (concurrent.futures.TimeoutError, Exception):  # noqa: BLE001 - best effort
            future.cancel()

    return (await anyio.to_thread.run_sync(lambda: call(*args, progress=progress))).to_dict()
