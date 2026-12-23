"""pytest plugin (registered under the pytest11 entry point group): bench tests against one
target, through the same core as the MCP server and the CLI.

Options, each with an environment variable as default:

- ``--embedmcp-target NAME``: the target under test (``EMBEDMCP_TARGET``)
- ``--embedmcp-profiles DIR``: the profiles root (``EMBEDMCP_PROFILES``, else ``./profiles``)
- ``--embedmcp-image PATH``: the image under test (``EMBEDMCP_IMAGE``)
- ``--embedmcp-baseline PATH``: the image the bench returns to, for A/B tests
  (``EMBEDMCP_BASELINE``)

A test whose fixture needs a missing option is skipped with the reason, so a bench suite
also runs (and skips) where there is no bench.

A test that takes the ``via`` fixture runs once per device interface of the target, e.g. over
REST and over the serial test API, so one test compares them. ``@pytest.mark.embedmcp_ops("a",
"b")`` narrows the runs to the interfaces that bind all of these operations; pass ``via=via``
to ``target.call``. Leases and the journal live in the state
directory (``EMBEDMCP_STATE_DIR``), shared with the MCP server: while a test session holds
the target, the server reports it busy, and the other way round.
"""

from __future__ import annotations

import os

import pytest

from embedmcp.frontends.pytest_plugin.fixtures import (  # noqa: F401  (fixtures)
    LAB_KEY,
    OperationFailed,
    baseline_image,
    embedmcp_lab,
    image,
    session_lab,
    target,
    via,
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


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "embedmcp_ops(*ops): run the test's 'via' over the interfaces that bind all these operations",
    )


def pytest_unconfigure(config: pytest.Config) -> None:
    lab = config.stash.get(LAB_KEY, None)
    if lab is not None:
        lab.close()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "via" not in metafunc.fixturenames:
        return
    name = metafunc.config.getoption("--embedmcp-target")
    if not name:  # the target fixture skips the test
        metafunc.parametrize("via", [None], ids=["no-target"], indirect=True)
        return
    described = session_lab(metafunc.config).describe_target(name)
    if not described.ok:
        raise pytest.UsageError(f"--embedmcp-target {name}: {described.summary}")
    marker = metafunc.definition.get_closest_marker("embedmcp_ops")
    wanted = set(marker.args) if marker else None
    ops = {op["name"]: set(op["interfaces"]) for op in described.data["operations"]}
    if wanted is None:
        ifaces = set().union(*ops.values()) if ops else set()
    else:
        unknown = wanted - set(ops)
        if unknown:
            raise pytest.UsageError(f"{metafunc.function.__name__}: {name} has no operation {', '.join(sorted(unknown))}")
        ifaces = set.intersection(*(ops[o] for o in wanted))
    if not ifaces:
        what = ", ".join(sorted(wanted)) if wanted else "any operation"
        reason = f"no interface of {name} binds {what}"
        metafunc.parametrize("via", [pytest.param(None, marks=pytest.mark.skip(reason=reason))],
                             ids=["none"], indirect=True)
        return
    metafunc.parametrize("via", sorted(ifaces), indirect=True)
