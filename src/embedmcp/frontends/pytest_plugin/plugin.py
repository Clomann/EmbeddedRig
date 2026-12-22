"""pytest plugin (registered under the pytest11 entry point group): bench tests against one
target, through the same core as the MCP server and the CLI.

Options, each with an environment variable as default:

- ``--embedmcp-target NAME``: the target under test (``EMBEDMCP_TARGET``)
- ``--embedmcp-profiles DIR``: the profiles root (``EMBEDMCP_PROFILES``, else ``./profiles``)
- ``--embedmcp-image PATH``: the image under test (``EMBEDMCP_IMAGE``)
- ``--embedmcp-baseline PATH``: the image the bench returns to, for A/B tests
  (``EMBEDMCP_BASELINE``)

A test whose fixture needs a missing option is skipped with the reason, so a bench suite
also runs (and skips) where there is no bench. Leases and the journal live in the state
directory (``EMBEDMCP_STATE_DIR``), shared with the MCP server: while a test session holds
the target, the server reports it busy, and the other way round.
"""

from __future__ import annotations

import os

import pytest

from embedmcp.frontends.pytest_plugin.fixtures import (  # noqa: F401  (fixtures)
    OperationFailed,
    baseline_image,
    embedmcp_lab,
    image,
    target,
)

OPTIONS = (
    ("target", "EMBEDMCP_TARGET", "the target under test"),
    ("profiles", "EMBEDMCP_PROFILES", "the profiles root (default: ./profiles)"),
    ("image", "EMBEDMCP_IMAGE", "the image under test"),
    ("baseline", "EMBEDMCP_BASELINE", "the image the bench returns to, for A/B tests"),
)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("embedmcp", "EmbeddedMCP bench tests")
    for name, env, help in OPTIONS:
        group.addoption(f"--embedmcp-{name}", default=os.environ.get(env) or None, help=f"{help} [${env}]")
