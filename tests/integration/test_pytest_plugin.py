"""The pytest plugin end to end: the example bench suite for the dummy device, run by pytest
in its own process against the simulator, as a project would run its bench tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from helpers import REPO_PROFILES

from embeddedrig.simulators.dummy_device.image import build_image

SUITE = REPO_PROFILES.parent / "examples" / "bench" / "dummy-device"
SMOKE = REPO_PROFILES.parent / "tests" / "hardware"


def run_suite(env: dict[str, str], *args: str, suite: Path = SUITE) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(suite), "-p", "no:cacheprovider", "-rs", *args],
        env={**os.environ, **env}, capture_output=True, text=True, timeout=120, check=False,
    )


def test_bench_suite_runs_against_the_target(env, state_dir, tmp_path):
    image, baseline = tmp_path / "new.bin", tmp_path / "baseline.bin"
    image.write_bytes(build_image("2.0.0"))
    baseline.write_bytes(build_image("0.9.0"))
    env = {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}

    run = run_suite(env, "--embeddedrig-target", "dummy-device", "--embeddedrig-profiles", str(REPO_PROFILES),
                    "--embeddedrig-image", str(image), "--embeddedrig-baseline", str(baseline))
    assert run.returncode == 0, run.stdout[-3000:]
    assert "6 passed" in run.stdout  # one test runs per interface

    # without a target the suite skips, and says why
    run = run_suite(env)
    assert run.returncode == 0, run.stdout[-3000:]
    assert "5 skipped" in run.stdout and "no target under test" in run.stdout


def test_labgrids_own_pytest_plugin_stays_out(tmp_path):
    """labgrid registers a pytest plugin with a ``target`` fixture too: a bench suite gets ours,
    unless the run asks for labgrid's environment."""
    suite = tmp_path / "test_plugins.py"
    suite.write_text(
        "def test_plugins(pytestconfig):\n"
        "    assert not pytestconfig.pluginmanager.hasplugin('labgrid')\n"
        "def test_target(request):\n"
        "    used = request._fixturemanager.getfixturedefs('target', request.node)[-1]\n"
        "    assert used.func.__module__.startswith('embeddedrig.')\n"
    )
    run = run_suite({}, suite=suite)
    assert run.returncode == 0 and "2 passed" in run.stdout, run.stdout[-3000:]


def test_board_smoke_test_runs_on_the_dummy_target(env, state_dir, tmp_path):
    """The smoke test for real boards (tests/hardware) works: here on the simulator, which has
    no power switch, so that step skips. Power cuts during an update need an option of their own."""
    image = tmp_path / "new.bin"
    image.write_bytes(build_image("2.0.0"))
    run = run_suite({**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}, "--run-hardware", "--embeddedrig-target",
                    "dummy-device", "--embeddedrig-profiles", str(REPO_PROFILES), "--embeddedrig-image", str(image),
                    suite=SMOKE)
    assert run.returncode == 0, run.stdout[-3000:]
    assert "4 passed, 4 skipped" in run.stdout and "no power capability" in run.stdout, run.stdout[-2000:]
