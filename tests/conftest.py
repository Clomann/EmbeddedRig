"""Shared test configuration: hardware tests are skipped unless --run-hardware is given."""
import pytest


def pytest_addoption(parser):
    parser.addoption("--run-hardware", action="store_true", help="run tests that need the real bench")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-hardware"):
        return
    skip = pytest.mark.skip(reason="needs the real bench (use --run-hardware)")
    for item in items:
        if "hardware" in item.keywords:
            item.add_marker(skip)
