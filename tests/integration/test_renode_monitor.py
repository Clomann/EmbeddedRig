"""The renode backend's monitor connection, against a fake monitor: sessions in quick succession
share one connection, an idle one closes for other clients, and a dropped one comes back."""

from __future__ import annotations

import socket
import threading
import time

import pytest
from helpers import REPO_PROFILES

from embeddedrig.bench.backends import renode
from embeddedrig.core.lab import Lab

TARGET = "zephyr-shell-renode"


class FakeMonitor:
    """Renode's monitor as the backend sees it: one client at a time, a prompt after a line,
    each command echoed and answered with nothing but the prompt."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.connections = 0
        self.open = 0
        self.commands: list[str] = []
        self.machine = "monitor"
        self._client: socket.socket | None = None
        threading.Thread(target=self._serve, daemon=True).start()

    def drop(self) -> None:
        """Close the client's connection, as a Renode that restarts."""
        if self._client is not None:
            self._client.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self.server.close()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.connections += 1
            self.open += 1
            self._client = client
            try:
                self._session(client)
            except OSError:
                pass
            finally:
                self.open -= 1
                self._client = None
                client.close()

    def _session(self, client: socket.socket) -> None:
        buf = b""
        while data := client.recv(4096):
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                command = line.decode().strip()
                if command:
                    self.commands.append(command)
                    client.sendall(line + b"\n\r")
                    if command.startswith("mach set "):
                        self.machine = command.split('"')[1]
                    elif command == "machine IsPaused":
                        client.sendall(b"False\r\n")
                client.sendall(f"\x1b[33m({self.machine}) \x1b[0m".encode())


@pytest.fixture
def fake():
    monitor = FakeMonitor()
    yield monitor
    monitor.close()


def _wait(condition, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def test_sessions_share_one_monitor_connection(fake, monkeypatch, state_dir):
    monkeypatch.setattr(renode, "LINGER_S", 0.5)
    lab = Lab(REPO_PROFILES, env={"RENODE_HOST": "127.0.0.1", "RENODE_MONITOR_PORT": str(fake.port)},
              state_dir=state_dir, holder="test-renode-monitor")
    try:
        # describe (the availability checks), reset, power cycle, describe: one connection
        assert lab.describe_target(TARGET).data["capabilities"]["flash"]["selected"] == "renode"
        assert lab.reset(TARGET, "hard").ok
        assert lab.power(TARGET, "cycle", off_time_s=0).ok
        assert lab.describe_target(TARGET).ok
        assert fake.connections == 1 and fake.open == 1
        assert fake.commands.count('mach set "STM32L072"') == 1  # the machine stays selected

        # idle, it closes, so other clients of that Renode get their turn
        assert _wait(lambda: fake.open == 0)
        assert lab.reset(TARGET, "hard").ok
        assert fake.connections == 2

        # dropped (a Renode that restarted): the next operation connects again
        fake.drop()
        assert _wait(lambda: fake.open == 0)
        assert lab.reset(TARGET, "hard").ok
        assert fake.connections == 3

        # the last session that uses it closes it at once
        monkeypatch.setattr(renode, "LINGER_S", 60)
        assert lab.reset(TARGET, "hard").ok
        assert fake.open == 1
    finally:
        lab.close()
    assert _wait(lambda: fake.open == 0, 1.0)


def test_the_emulation_is_paused_before_its_cpus_halt(fake, state_dir):
    """With every CPU halted, Renode's virtual time runs far ahead of the host's, and the next
    boot stays silent until the host has caught up."""
    lab = Lab(REPO_PROFILES, env={"RENODE_HOST": "127.0.0.1", "RENODE_MONITOR_PORT": str(fake.port)},
              state_dir=state_dir, holder="test-renode-monitor")
    try:
        for operation in (lambda: lab.power(TARGET, "off"), lambda: lab.reset(TARGET, "halt")):
            fake.commands.clear()
            assert operation().ok
            halt = next(i for i, c in enumerate(fake.commands) if "IsHalted = True" in c)
            assert [c for c in fake.commands[:halt] if c in ("pause", "start")] == ["pause"], fake.commands
    finally:
        lab.close()
