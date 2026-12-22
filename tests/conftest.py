"""Shared test configuration: tests that need the real bench or a running Renode are skipped
unless --run-hardware or --run-renode is given."""
import pytest

_OPTIONAL = {"hardware": "needs the real bench", "renode": "needs a running Renode"}


def pytest_addoption(parser):
    parser.addoption("--run-hardware", action="store_true", help="run tests that need the real bench")
    parser.addoption("--run-renode", action="store_true", help="run tests that need a running Renode (RENODE_HOST)")


def pytest_collection_modifyitems(config, items):
    for marker, reason in _OPTIONAL.items():
        if config.getoption(f"--run-{marker}"):
            continue
        skip = pytest.mark.skip(reason=f"{reason} (use --run-{marker})")
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)
