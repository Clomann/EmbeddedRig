"""Serial ports given as URLs: the console and the serial test API reached over
``socket://host:port``, as a simulator's UART or an RTT server offers them."""

from __future__ import annotations

import os
import select
import socket
import threading
import tty

import pytest
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab

LABGRID = {"DUMMY_DEVICE_CONSOLE_DRIVER": "labgrid"}


class PtyOverTcp:
    """Serves one pty on a local TCP port, like Renode's UART socket terminal."""

    def __init__(self, path: str) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        tty.setraw(self.fd)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"socket://127.0.0.1:{self.server.getsockname()[1]}"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self.server.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _ = self.server.accept()
            except TimeoutError:
                continue
            with conn:
                self._forward(conn)

    def _forward(self, conn: socket.socket) -> None:
        while not self._stop.is_set():
            ready = select.select([self.fd, conn], [], [], 0.1)[0]
            if self.fd in ready:
                conn.sendall(os.read(self.fd, 4096))
            if conn in ready:
                data = conn.recv(4096)
                if not data:
                    return
                os.write(self.fd, data)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2)
        self.server.close()
        os.close(self.fd)


@pytest.fixture
def socket_env(env):
    bridges = {key: PtyOverTcp(env[key]) for key in ("DUMMY_DEVICE_CONSOLE_PTY", "DUMMY_DEVICE_API_PTY")}
    yield {**env, **{key: b.url for key, b in bridges.items()}}
    for b in bridges.values():
        b.close()


def _scenario(lab: Lab) -> dict:
    assert lab.reset("dummy-device").ok
    banner = lab.console_expect("dummy-device", r"ready \(fw (\S+)\)", 3.0)
    assert banner.ok, banner.summary
    reply = lab.device_call("dummy-device", "get_version", via="test_api")
    assert reply.ok, reply.summary
    return {"banner": banner.data["groups"], "version": reply.data["result"]}


def test_console_and_test_api_over_a_socket_url(env, socket_env, state_dir):
    """A/B over the port kind and the console's backend: the same scenario through the pty and
    through socket://, on our own backend and on labgrid's."""
    results = []
    for variant in (env, socket_env, {**env, **LABGRID}, {**socket_env, **LABGRID}):
        lab = Lab(REPO_PROFILES, env=variant, state_dir=state_dir, holder="test-lab")
        try:
            results.append(_scenario(lab))
        finally:
            lab.close()
    assert results == 4 * [{"banner": {"1": "0.9.0"}, "version": {"fw": "0.9.0", "hw": 1}}]

    # bench_status checks a socket:// port by connecting to it
    lab = Lab(REPO_PROFILES, env={**socket_env, "DUMMY_DEVICE_API_PTY": "socket://127.0.0.1:1"},
              state_dir=state_dir, holder="test-lab")
    try:
        status = lab.bench_status("dummy").data["benches"]["dummy"]
        assert status["uart-con"]["status"] == "ok" and status["uart-api"]["status"] == "unavailable"
    finally:
        lab.close()

    # a URL nobody serves fails like a missing port, when it is opened
    unserved = {**env, "DUMMY_DEVICE_API_PTY": "socket://127.0.0.1:1"}
    lab = Lab(REPO_PROFILES, env=unserved, state_dir=state_dir, holder="test-lab")
    try:
        result = lab.device_call("dummy-device", "get_version", via="test_api")
        assert not result.ok and result.error["code"] == "resource_unavailable", result
    finally:
        lab.close()


def test_a_directory_is_no_serial_port(env, state_dir, tmp_path):
    """A port's path that names a directory, as a by-id folder does when the variable for the
    port's name is empty, is unavailable, and the console says why instead of failing to open."""
    lab = Lab(REPO_PROFILES, env={**env, "DUMMY_DEVICE_CONSOLE_PTY": str(tmp_path)}, state_dir=state_dir)
    try:
        uart = lab.bench_status("dummy").data["benches"]["dummy"]["uart-con"]
        assert uart["status"] == "unavailable" and "is a directory" in uart["detail"], uart
        read = lab.console_read("dummy-device")
        assert not read.ok and "is a directory" in read.summary, read.summary
    finally:
        lab.close()
