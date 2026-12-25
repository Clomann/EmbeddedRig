"""MCP resources: what the bench looks like, without acting on it.

Reading a resource takes no lease, moves no cursor and is not journaled, so dashboards and
other observers can poll them next to an agent. Each returns a result dict as JSON.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from embeddedrig.core.lab import Lab
from embeddedrig.core.results import Result

_JSON = "application/json"


def _json(result: Result) -> str:
    return json.dumps(result.to_dict(), indent=1)


def register(server: MCPServer, lab: Lab) -> None:
    @server.resource("embeddedrig://profiles", name="profiles", mime_type=_JSON)
    def profiles() -> str:
        """Loaded profiles (benches, boards, targets, APIs) after validation and ${VAR}
        expansion, each with its source file, and the problems found while loading."""
        return _json(lab.profiles_info())

    @server.resource("embeddedrig://leases", name="leases", mime_type=_JSON)
    def leases() -> str:
        """Who holds each target and bench resource, in this server or another process."""
        return _json(lab.lease_status())

    @server.resource("embeddedrig://journal", name="journal", mime_type=_JSON)
    def journal() -> str:
        """The last 100 operations on the bench, by this server, test runs and the CLI."""
        return _json(lab.journal_read())

    @server.resource("embeddedrig://journal{?since,limit,target}", name="journal-page", mime_type=_JSON)
    def journal_page(since: int | None = None, limit: int = 100, target: str | None = None) -> str:
        """Journal entries after cursor ``since`` (the ``end`` of an earlier read)."""
        return _json(lab.journal_read(since, limit, target))

    @server.resource("embeddedrig://{target}/console{?since}", name="console", mime_type=_JSON)
    def console(target: str, since: int | None = None) -> str:
        """Console output the server has buffered for a target after cursor ``since``; empty
        until an operation opened the console."""
        return _json(lab.console_peek(target, since))
