"""pytest plugin (registered under the pytest11 entry point group): bench tests against one
target, through the same core as the MCP server and the CLI.

Options, each with an environment variable as default:

- ``--embeddedrig-target NAME``: the target under test (``EMBEDDEDRIG_TARGET``)
- ``--embeddedrig-profiles DIR[:DIR...]``: the profiles folders (``EMBEDDEDRIG_PROFILES``, else ``./profiles``)
- ``--embeddedrig-image PATH``: the image under test (``EMBEDDEDRIG_IMAGE``)
- ``--embeddedrig-baseline PATH``: the image the bench returns to, for A/B tests
  (``EMBEDDEDRIG_BASELINE``)

A test whose fixture needs a missing option is skipped with the reason, so a bench suite
also runs (and skips) where there is no bench.

A test that takes the ``via`` fixture runs once per device interface of the target, e.g. over
REST and over the serial test API, so one test compares them. ``@pytest.mark.embeddedrig_ops("a",
"b")`` narrows the runs to the interfaces that bind all of these operations; pass ``via=via``
to ``target.call``. Leases and the journal live in the state
directory (``EMBEDDEDRIG_STATE_DIR``), shared with the MCP server: while a test session holds
the target, the server reports it busy, and the other way round.
"""

from __future__ import annotations

import os

import pytest

from embeddedrig.frontends.pytest_plugin import fixtures
from embeddedrig.frontends.pytest_plugin.fixtures import LAB_KEY, session_lab

OPTIONS = (
    ("target", "EMBEDDEDRIG_TARGET", "the target under test"),
    ("profiles", "EMBEDDEDRIG_PROFILES", "the profiles folder, or several like PATH (default: ./profiles)"),
    ("image", "EMBEDDEDRIG_IMAGE", "the image under test"),
    ("baseline", "EMBEDDEDRIG_BASELINE", "the image the bench returns to, for A/B tests"),
)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("embeddedrig", "EmbeddedRig bench tests")
    for name, env, help in OPTIONS:
        group.addoption(f"--embeddedrig-{name}", default=os.environ.get(env) or None, help=f"{help} [${env}]")


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    """Register the fixtures, and keep labgrid's own pytest plugin out. pytest loads it wherever
    labgrid is installed for its drivers, and it has a ``target`` fixture too; the one registered
    last wins, so ours are registered here, after all plugins are loaded. A run that uses
    labgrid's environment (``--lg-env`` or ``LG_ENV``) and names no target of ours is labgrid's."""
    if getattr(config.option, "lg_env", None) or os.environ.get("LG_ENV"):
        if not config.getoption("--embeddedrig-target"):
            return
    else:
        config.pluginmanager.set_blocked("labgrid")
    config.pluginmanager.register(fixtures, "embeddedrig-fixtures")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "embeddedrig_ops(*ops): run the test's 'via' over the interfaces that bind all these operations",
    )


def pytest_unconfigure(config: pytest.Config) -> None:
    lab = config.stash.get(LAB_KEY, None)
    if lab is not None:
        lab.close()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "via" not in metafunc.fixturenames:
        return
    name = metafunc.config.getoption("--embeddedrig-target")
    if not name:  # the target fixture skips the test
        metafunc.parametrize("via", [None], ids=["no-target"], indirect=True)
        return
    described = session_lab(metafunc.config).describe_target(name)
    if not described.ok:
        raise pytest.UsageError(f"--embeddedrig-target {name}: {described.summary}")
    marker = metafunc.definition.get_closest_marker("embeddedrig_ops")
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
