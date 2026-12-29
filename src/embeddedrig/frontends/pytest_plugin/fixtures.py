"""Fixtures: embeddedrig_lab, target, image, baseline_image, and ``via`` (see ``plugin``).

``target`` is the target under test as a ``BenchTarget``: each method runs one operation of
the core (as the MCP tools do) and returns its data, or raises ``OperationFailed``, an
``AssertionError``, so pytest reports a failed operation as a failed test with the summary and
hint. Tests check expected failures with ``pytest.raises(OperationFailed)``.
"""

from __future__ import annotations

import functools
import os
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import pytest

from embeddedrig.core import renamed
from embeddedrig.core.config.loader import profile_folders
from embeddedrig.core.lab import Lab
from embeddedrig.core.results import Result


class OperationFailed(AssertionError):
    """An operation on the target failed; ``code`` and ``details`` as in the MCP result."""

    def __init__(self, result: Result) -> None:
        error = result.error or {}
        self.result = result
        self.code: str | None = error.get("code")
        self.details: dict[str, Any] = error.get("details") or {}
        hint = self.details.get("hint")
        super().__init__(result.summary + (f" (hint: {hint})" if hint else ""))


def _old_names(operation: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """The method takes the operation's arguments by their old names too, with a warning."""

    def decorate(method: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(method)
        def wrapper(self: Any, *args: Any, **given: Any) -> Any:
            given, notes = renamed.arguments(operation, given)
            _warn(notes)
            return method(self, *args, **given)

        return wrapper

    return decorate


class BenchTarget:
    """The target under test on its bench."""

    def __init__(self, lab: Lab, name: str) -> None:
        self.lab, self.name = lab, name

    def describe(self) -> dict[str, Any]:
        return _data(self.lab.describe_target(self.name))

    @_old_names("device_call")
    def call(self, op: str, *, via: str | None = None, timeout_s: float | None = None, **args: Any) -> Any:
        """Run a device API operation; its result."""
        return _data(self.lab.device_call(self.name, op, args or None, via, timeout_s))["result"]

    @_old_names("device_wait")
    def wait_for(
        self, op: str, timeout_s: float = 20.0, interval_s: float = 0.5, *, via: str | None = None, **args: Any
    ) -> Any:
        """Repeat ``call(op)`` until the device answers it (e.g. after a reset); its result.
        Fails with code ``timeout``."""
        return _data(self.lab.device_wait(self.name, op, args or None, via, timeout_s, interval_s))["result"]

    def flash(
        self,
        image: str | Path | None = None,
        verify: bool = True,
        wait_s: float | None = None,
        slot: str | None = None,
    ) -> dict[str, Any]:
        """Flash ``image`` (default: the last build's, or the ``slot``'s own, for a target with
        several); ``wait_s`` as for ``reset``."""
        return _data(self.lab.flash(self.name, _path(image), verify=verify, wait_s=wait_s, slot=slot))

    def reset(self, kind: str = "hard", wait_s: float | None = None) -> dict[str, Any]:
        """Reset, and with ``wait_s`` wait that long at most until the device answers its
        interface's health request; ``up`` says after how long it did."""
        return _data(self.lab.reset(self.name, kind, wait_s))

    @_old_names("power")
    def power(self, action: str, off_time_s: float = 1.0, wait_s: float | None = None) -> dict[str, Any]:
        """Switch the power: ``on``, ``off`` or ``cycle``; the outlet's ``state`` and when
        what loses power with the target was ``back``; ``wait_s`` as for ``reset``."""
        return _data(self.lab.power(self.name, action, off_time_s, wait_s))

    def update(self, image: str | Path | None = None, version: str | None = None) -> dict[str, Any]:
        """Update through the device's own update path; ``old_version``, ``new_version``, ..."""
        return _data(self.lab.device_update(self.name, _path(image), version))

    def update_status(self) -> dict[str, Any]:
        return _data(self.lab.update_status(self.name))

    def image_info(self, image: str | Path | None = None) -> dict[str, Any]:
        """Size, CRC-32 and the version the image names (``None`` if unknown)."""
        return _data(self.lab.image_info(self.name, _path(image)))

    def ensure_state(self, state: str, force: bool = False) -> dict[str, Any]:
        return _data(self.lab.ensure_state(self.name, state, force))

    def debug(self, core: str | None = None) -> BenchDebugger:
        """Attach the debugger to the core (``core`` names one of several) and halt it; use
        it in a ``with`` block, which detaches at its end."""
        return BenchDebugger(self.lab, self.name, core)

    def debug_mode(self, mode: str) -> dict[str, Any]:
        """``direct``: free the GDB servers for a debugger outside EmbeddedRig, keeping the
        lease; ``managed``: back to the debug operations here."""
        return _data(self.lab.debug_mode(self.name, mode))

    def run(self, op: str, **args: Any) -> Any:
        """Any other operation on the target, by its core name (``console_expect``,
        ``signal_capture``, ...), as ``journal_export`` writes them; its data."""
        op, notes = renamed.operation(op)
        args, old_names = renamed.arguments(op, args)
        _warn(notes + old_names)
        fn = getattr(self.lab, op, None)
        if not getattr(fn, "journaled", False):
            raise ValueError(f"'{op}' is not an operation on a target")
        return _data(fn(self.name, **args))


class BenchDebugger:
    """A debug session on one core of the target, attached from creation until ``detach`` or
    the end of a ``with`` block; the core runs on after it. ``attached`` is the core's status
    at the attach."""

    def __init__(self, lab: Lab, name: str, core: str | None = None) -> None:
        self.lab, self.name, self.core = lab, name, core
        self.attached: dict[str, Any] = _data(lab.debug_attach(name, core))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.detach()

    def status(self) -> dict[str, Any]:
        """``state``; halted: ``pc``, ``sp``, ``lr`` (hex) and where the PC is."""
        return _data(self.lab.debug_status(self.name, self.core))

    def halt(self) -> dict[str, Any]:
        return _data(self.lab.debug_halt(self.name, self.core))

    def resume(self) -> dict[str, Any]:
        return _data(self.lab.debug_resume(self.name, self.core))

    def step(self) -> dict[str, Any]:
        """One instruction; the status after it."""
        return _data(self.lab.debug_step(self.name, self.core))

    def breakpoint(self, at: int | str | None = None, action: str = "set") -> dict[str, Any]:
        """``set`` a breakpoint at ``at`` (an address, or a symbol of the core's ELF:
        ``FILE:SYMBOL``, ``SYMBOL+OFFSET``), ``clear`` it (all without ``at``), or ``list`` them;
        the session's ``breakpoints`` after it."""
        return _data(self.lab.debug_breakpoint(self.name, at, action, self.core))

    @_old_names("debug_wait")
    def wait(self, timeout_s: float = 10.0) -> dict[str, Any]:
        """The status once the core halts (at a breakpoint); ``OperationFailed`` with code
        ``timeout`` if it still runs after ``timeout_s`` seconds."""
        return _data(self.lab.debug_wait(self.name, timeout_s, self.core))

    def registers(self) -> dict[str, int]:
        registers = _data(self.lab.debug_registers(self.name, self.core))["registers"]
        return {k: int(v, 16) for k, v in registers.items()}

    def read_memory(self, address: int | str, size: int) -> bytes:
        return bytes.fromhex(_data(self.lab.debug_read_memory(self.name, address, size, self.core))["hex"])

    def fault(self) -> dict[str, Any]:
        """The decoded fault (as ``fault_decode``) and the debugger's ``evidence``."""
        return _data(self.lab.debug_fault(self.name, self.core))

    def call(self, tool: str, *, confirm: bool = False, **args: Any) -> dict[str, Any]:
        """One of the debugger's own tools; its ``text`` and what was ``parsed`` from it."""
        return _data(self.lab.debug_call(self.name, tool, args or None, self.core, confirm))

    def detach(self) -> dict[str, Any]:
        return _data(self.lab.debug_detach(self.name, self.core))


def _path(image: str | Path | None) -> str | None:
    return None if image is None else str(image)


def _warn(notes: list[str]) -> None:
    """pytest lists these at the end of a run, with the line of the test."""
    for text in notes:
        warnings.warn(text, DeprecationWarning, stacklevel=3)


def _data(result: Result) -> Any:
    if not result.ok:
        raise OperationFailed(result)
    return result.data


def _option(request: pytest.FixtureRequest, name: str) -> str | None:
    return request.config.getoption(f"--embeddedrig-{name}")


LAB_KEY = pytest.StashKey[Lab]()


def session_lab(config: pytest.Config) -> Lab:
    """The session's Lab on the profiles root, made on first use (collection may need it);
    the plugin closes it, releasing its leases, when the session ends."""
    if LAB_KEY not in config.stash:
        folders = profile_folders(config.getoption("--embeddedrig-profiles") or "profiles")
        config.stash[LAB_KEY] = Lab(folders, holder=f"pytest:{os.getpid()}")
    return config.stash[LAB_KEY]


@pytest.fixture(scope="session")
def embeddedrig_lab(request: pytest.FixtureRequest) -> Lab:
    """The session's Lab on the profiles root; it releases its leases when the session ends."""
    return session_lab(request.config)


@pytest.fixture(scope="session")
def target(request: pytest.FixtureRequest, embeddedrig_lab: Lab) -> BenchTarget:
    """The target under test (--embeddedrig-target); skips the test if none is given."""
    name = _option(request, "target")
    if not name:
        pytest.skip("no target under test (--embeddedrig-target or EMBEDDEDRIG_TARGET)")
    return BenchTarget(embeddedrig_lab, name)


@pytest.fixture
def via(request: pytest.FixtureRequest) -> str | None:
    """The device interface this run of the test uses; the plugin runs a test that takes it once
    per interface of the target (narrowed by ``@pytest.mark.embeddedrig_ops``)."""
    return getattr(request, "param", None)


@pytest.fixture(scope="session")
def image(request: pytest.FixtureRequest) -> Path:
    """The image under test (--embeddedrig-image); skips the test if none is given."""
    return _image(request, "image", "the image under test")


@pytest.fixture(scope="session")
def baseline_image(request: pytest.FixtureRequest) -> Path:
    """The image the bench returns to (--embeddedrig-baseline), for A/B tests."""
    return _image(request, "baseline", "a baseline image")


def _image(request: pytest.FixtureRequest, option: str, what: str) -> Path:
    value = _option(request, option)
    if not value:
        pytest.skip(f"no {what} (--embeddedrig-{option} or EMBEDDEDRIG_{option.upper()})")
    path = Path(value)
    if not path.is_file():
        raise pytest.UsageError(f"--embeddedrig-{option}: {path} is not a file")
    return path
