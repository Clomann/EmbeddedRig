"""An instrument powered on demand (decision 0007): the dummy bench's logic analyzer sits behind a
``command`` outlet, as a Saleae on a managed USB hub's port. Its link to the simulator is a port
that accepts connections only while the outlet's state file says on, as the analyzer is gone from
the bus while its port is off."""

from __future__ import annotations

import contextlib
import re
import shlex
import shutil
import socket
import threading
import time

import pytest
import yaml
from helpers import REPO_PROFILES, Proxy

from embeddedrig.core.lab import Lab

TARGET = "dummy-device"


class SwitchedLink:
    """Forwards to the simulator's probe port while ``gate`` holds ``on``; otherwise nothing
    listens on ``port``."""

    def __init__(self, target_port: int, gate) -> None:
        self.target, self.gate = target_port, gate
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.server: socket.socket | None = None
        self._stop = threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def _on(self) -> bool:
        try:
            return self.gate.read_text().strip() == "on"
        except OSError:
            return False

    def _watch(self) -> None:
        while not self._stop.wait(0.02):
            if self._on() and self.server is None:
                self.server = socket.create_server(("127.0.0.1", self.port))
                threading.Thread(target=self._accept, args=(self.server,), daemon=True).start()
            elif not self._on() and self.server is not None:
                self._close_server()

    def _accept(self, server: socket.socket) -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            upstream = socket.create_connection(("127.0.0.1", self.target))
            threading.Thread(target=Proxy._pump, args=(client, upstream, None, 0.0), daemon=True).start()
            threading.Thread(target=Proxy._pump, args=(upstream, client, None, 0.0), daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        if self.server is not None:
            self._close_server()

    def _close_server(self) -> None:
        with contextlib.suppress(OSError):  # macOS: not connected
            self.server.shutdown(socket.SHUT_RDWR)  # on Linux the waiting accept() keeps the port open else
        self.server.close()
        self.server = None


@pytest.fixture
def outlet(tmp_path):
    state, log = tmp_path / "la-power", tmp_path / "switched.log"
    state.write_text("off\n")
    return {"state": state, "log": log}


@pytest.fixture
def link(sim, outlet):
    link = SwitchedLink(sim.probe.port, outlet["state"])
    yield link
    link.close()


def _profiles(root, outlet, link_port: int, timeout: float = 3.0, *, then: str = "", settle: float = 0.0):
    """``then``: shell commands run in the background after the outlet's on, e.g. to take the
    link away and back as an instrument that comes up in stages."""
    shutil.copytree(REPO_PROFILES, root)
    path = root / "benches" / "dummy.yaml"
    bench = yaml.safe_load(path.read_text())
    state, log = shlex.quote(str(outlet["state"])), shlex.quote(str(outlet["log"]))
    bench["resources"]["la-power"] = {
        "type": "power_switch", "backend": "command",
        "on": f"echo on > {state}; echo la-on >> {log}" + (f"; ({then}) >/dev/null 2>&1 &" if then else ""),
        "off": f"echo off > {state}; echo la-off >> {log}",
        "state": f"cat {state}",
    }
    bench["resources"]["la"]["port"] = link_port
    bench["resources"]["la"]["power"] = {"switch": "la-power", "idle_off": 0.6, "timeout": timeout, "settle": settle}
    path.write_text(yaml.safe_dump(bench))
    return root


def _log(outlet) -> list[str]:
    return outlet["log"].read_text().split() if outlet["log"].exists() else []


def test_the_analyzer_is_on_only_while_it_is_used(env, state_dir, tmp_path, outlet, link):
    lab = Lab(_profiles(tmp_path / "profiles", outlet, link.port), env=env, state_dir=state_dir, holder="test")
    try:
        la = lab.bench_status("dummy").data["benches"]["dummy"]["la"]
        assert la["status"] == "off" and "la-power" in la["detail"], la

        first = lab.signal_capture(TARGET, ["PWM_OUT"])
        assert first.ok, first.summary
        assert any(w.startswith("la: switched on at la-power, present after") for w in first.warnings), first.warnings
        assert _log(outlet) == ["la-on"]
        assert lab.leases.holder("resource:dummy/la-power") is not None  # the target's lease covers it

        again = lab.signal_capture(TARGET, ["PWM_OUT"])  # within idle_off: no switching
        assert again.ok and not again.warnings and _log(outlet) == ["la-on"]

        deadline = time.monotonic() + 5
        while _log(outlet) != ["la-on", "la-off"]:
            assert time.monotonic() < deadline, _log(outlet)
            time.sleep(0.05)
        assert lab.bench_status("dummy").data["benches"]["dummy"]["la"]["status"] == "off"

        assert lab.signal_capture(TARGET, ["PWM_OUT"]).ok  # on again when used
        assert _log(outlet) == ["la-on", "la-off", "la-on"]
    finally:
        lab.close()
    assert _log(outlet) == ["la-on", "la-off", "la-on", "la-off"]  # off when the lease ends


def test_an_analyzer_that_doesnt_come_back(env, state_dir, tmp_path, outlet):
    with socket.socket() as s:  # a port nothing will listen on
        s.bind(("127.0.0.1", 0))
        nowhere = s.getsockname()[1]
    lab = Lab(_profiles(tmp_path / "profiles", outlet, nowhere, timeout=0.5), env=env, state_dir=state_dir)
    try:
        failed = lab.signal_capture(TARGET, ["PWM_OUT"])
        assert failed.error["code"] == "resource_unavailable", failed
        assert "la: switched on at la-power, but not present within 0.5 s" in failed.summary
        assert _log(outlet) == ["la-on", "la-off"]  # left off again
    finally:
        lab.close()
    assert _log(outlet) == ["la-on", "la-off"]


def test_an_analyzer_that_comes_up_in_stages(env, state_dir, tmp_path, outlet, link):
    """Like a Saleae that shows up, loads its firmware and reconnects: there at once, gone 0.5 s
    after the outlet's on, back at 2.3 s. ``settle`` waits past the first appearance."""
    state = shlex.quote(str(outlet["state"]))
    stages = f"sleep 0.5; echo off > {state}; sleep 1.8; echo on > {state}"
    lab = Lab(_profiles(tmp_path / "profiles", outlet, link.port, then=stages, settle=1.2), env=env, state_dir=state_dir)
    try:
        capture = lab.signal_capture(TARGET, ["PWM_OUT"])
        assert capture.ok, capture.summary
        note = next(w for w in capture.warnings if w.startswith("la: switched on at la-power"))
        assert float(re.search(r"present after ([0-9.]+) s", note).group(1)) >= 2.0, note
    finally:
        lab.close()
