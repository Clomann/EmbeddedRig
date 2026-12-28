"""Shared test configuration: tests that need the real bench or a running Renode are skipped
unless --run-hardware, --run-power-cuts or --run-renode is given; --gate picks the fast regression gate."""
from pathlib import Path

import pytest

_OPTIONAL = {"hardware": "needs the real bench", "renode": "needs a running Renode",
             "power-cuts": "cuts the power during an update"}

# The fast gate (decision 0008): scenarios that go through the bench layer from the MCP tools, the
# CLI or Lab down, so they stay the same while the backends below them change.
_GATE = {
    "test_build_flash_console", "test_can", "test_cli_flow", "test_console", "test_debug", "test_ensure_state",
    "test_flashers", "test_hold", "test_lease_idle", "test_leases", "test_logic_analyzers", "test_power",
    "test_power_on_demand", "test_pytest_plugin", "test_safety", "test_serial_url", "test_uhubctl",
}


def pytest_addoption(parser):
    parser.addoption("--run-hardware", action="store_true", help="run tests that need the real bench")
    parser.addoption("--run-power-cuts", action="store_true", help="cut a real board's power during an update")
    parser.addoption("--run-renode", action="store_true", help="run tests that need a running Renode (RENODE_HOST)")
    parser.addoption("--console-driver", help="the dummy target's console backend, to run any scenario on another one")
    parser.addoption("--gate", action="store_true", help="only the fast gate: scenarios through the bench layer")


def pytest_ignore_collect(collection_path: Path, config):
    if config.getoption("--gate") and collection_path.suffix == ".py" and collection_path.name.startswith("test_"):
        return collection_path.stem not in _GATE or None
    return None


def pytest_collection_modifyitems(config, items):
    for marker, reason in _OPTIONAL.items():
        if config.getoption(f"--run-{marker}"):
            continue
        skip = pytest.mark.skip(reason=f"{reason} (use --run-{marker})")
        for item in items:
            if marker.replace("-", "_") in item.keywords:
                item.add_marker(skip)
