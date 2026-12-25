"""The panel's only way to the bench: an MCP client session to the server.

Tool results and resources are the server's ``{ok, summary, data, ...}`` dicts; anything else
the server sends (a protocol error, a tool that is not ours) is turned into one, so the UI has
a single shape to show.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self

from mcp import Client

Progress = Callable[[float, float | None, str | None], Awaitable[None]]


@dataclass(frozen=True)
class ToolInfo:
    name: str
    description: str
    schema: dict[str, Any]
    read_only: bool


class PanelClient:
    """``async with PanelClient(url) as c``: one session; enter and leave it in the same task."""

    def __init__(self, server: Any) -> None:
        self.server = server  # a URL like http://127.0.0.1:8000/mcp (or a server, in tests)
        self._client: Client | None = None

    async def __aenter__(self) -> Self:
        self._client = Client(self.server, cache=None)
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.__aexit__(*exc)  # type: ignore[arg-type]

    @property
    def client(self) -> Client:
        if self._client is None:
            raise RuntimeError("not connected")
        return self._client

    @property
    def instructions(self) -> str:
        return self.client.instructions or ""

    async def tools(self) -> list[ToolInfo]:
        listing = await self.client.list_tools()
        return [
            ToolInfo(
                name=t.name,
                description=(t.description or "").strip(),
                schema=t.input_schema or {},
                read_only=bool(t.annotations and t.annotations.read_only_hint),
            )
            for t in sorted(listing.tools, key=lambda t: t.name)
        ]

    async def call(self, name: str, args: dict[str, Any], progress: Progress | None = None) -> dict[str, Any]:
        result = await self.client.call_tool(name, args, progress_callback=progress)
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            return {"ok": False, "summary": text or f"{name} failed", "data": None, "warnings": []}
        if result.structured_content is not None:
            return result.structured_content.get("result", result.structured_content)
        try:
            return json.loads(text)
        except ValueError:
            return {"ok": True, "summary": text, "data": None, "warnings": []}

    async def resource(self, uri: str) -> dict[str, Any]:
        result = await self.client.read_resource(uri)
        text = getattr(result.contents[0], "text", None) if result.contents else None
        if text is None:
            return {"ok": False, "summary": f"{uri}: no text content", "data": None}
        return json.loads(text)
