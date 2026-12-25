"""Running a target's bench suite: pytest in its own process with the EmbeddedRig plugin
pointed at the target, and the outcome read back from its JUnit XML."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from embeddedrig.core.errors import OperationTimeout, ToolFailed

OUTCOMES = ("passed", "failed", "error", "skipped")
_TAGS = {"failure": "failed", "error": "error", "skipped": "skipped"}


@dataclass
class TestRun:
    junit: Path
    output: Path
    exit_code: int
    duration_s: float
    tests: list[dict[str, Any]] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        found = Counter(t["outcome"] for t in self.tests)
        return {o: found.get(o, 0) for o in OUTCOMES}


def run_suite(
    path: Path,
    run_dir: Path,
    pytest_args: list[str],
    env: dict[str, str],
    timeout_s: float,
) -> TestRun:
    """Run pytest on ``path`` and parse its JUnit XML; output and XML stay in ``run_dir``."""
    if importlib.util.find_spec("pytest") is None:
        raise ToolFailed("pytest is not installed where EmbeddedRig runs", hint="pip install embeddedrig[pytest]")
    run_dir.mkdir(parents=True, exist_ok=True)
    junit, output = run_dir / "junit.xml", run_dir / "output.txt"
    cmd = [sys.executable, "-m", "pytest", str(path), "-p", "no:cacheprovider", "-rfE",
           f"--junitxml={junit}", *pytest_args]
    cwd = path if path.is_dir() else path.parent
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired as exc:
        output.write_text(_text(exc.stdout) + _text(exc.stderr))
        raise OperationTimeout(f"the suite did not finish within {timeout_s:g} s", output=str(output)) from None
    output.write_text(proc.stdout + proc.stderr)
    if not junit.is_file():
        tail = (proc.stdout + proc.stderr)[-2000:]
        raise ToolFailed(f"pytest did not run the suite (exit code {proc.returncode})", output=str(output), tail=tail)
    return _parse(junit, output, proc.returncode)


def _parse(junit: Path, output: Path, exit_code: int) -> TestRun:
    root = ET.parse(junit).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    duration = sum(float(s.get("time") or 0) for s in suites)
    run = TestRun(junit, output, exit_code, round(duration, 3))
    for case in root.iter("testcase"):
        test: dict[str, Any] = {
            "name": case.get("name"),
            "file": case.get("file") or case.get("classname"),
            "outcome": "passed",
            "duration_s": round(float(case.get("time") or 0), 3),
        }
        for tag, outcome in _TAGS.items():
            element = case.find(tag)
            if element is not None:
                test["outcome"] = outcome
                message = (element.get("message") or element.text or "").strip()
                if message:
                    test["message"] = message[:500]
                break
        run.tests.append(test)
    return run


def _text(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value or ""
