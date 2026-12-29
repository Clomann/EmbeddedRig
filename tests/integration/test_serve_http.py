"""``serve`` over HTTP: what it says and accepts when it listens on more than this machine."""

from __future__ import annotations

import pytest
from helpers import REPO_PROFILES
from mcp.server.mcpserver import MCPServer
from starlette.testclient import TestClient

from embeddedrig.frontends.cli.main import main


@pytest.fixture
def serve(env, state_dir, monkeypatch):
    """Run ``embeddedrig serve ARGS``; return a function giving the status of a request to HOST.
    The server's own app answers it, without a port that is open to the network."""
    monkeypatch.setenv("EMBEDDEDRIG_STATE_DIR", str(state_dir))

    clients = []

    def start(*args: str):

        def run(self, transport, *, port, **kwargs):
            clients.append(TestClient(self.streamable_http_app(**kwargs)).__enter__())

        monkeypatch.setattr(MCPServer, "run", run)
        argv = ["--profiles", str(REPO_PROFILES), "serve", "--transport", "streamable-http", *args]
        assert main(argv) == 0

        def status(host: str, origin: str | None = None) -> int:
            headers = {"host": host, "content-type": "application/json", "accept": "application/json, text/event-stream"}
            headers |= {"origin": origin} if origin else {}
            return clients[-1].post("/mcp", json={}, headers=headers).status_code

        return status

    yield start
    for client in clients:
        client.__exit__(None, None, None)


@pytest.mark.parametrize("address, own", [("0.0.0.0", None), ("192.0.2.7", "192.0.2.7"), ("2001:db8::7", "[2001:db8::7]")])
def test_no_address_accepts_foreign_names(serve, address, own):
    """A web page can point its own name at this machine: such a request is refused on every address."""
    status = serve("--host", address)
    assert status("evil.example:8000") == 421
    assert {status(f"{name}:8000") for name in ("127.0.0.1", "localhost", own or "localhost")} == {400}


def test_network_address_warns_and_takes_further_names(serve, capsys):
    status = serve("--host", "0.0.0.0", "--allowed-host", "bench.example")
    assert "without a login" in capsys.readouterr().err
    assert status("evil.example:8000") == 421
    assert status("bench.example:8000") == status("127.0.0.1:8000") == 400  # accepted; the empty body isn't
    assert status("127.0.0.1:8000", origin="http://evil.example") == 403


def test_local_address_needs_no_warning(serve, capsys):
    status = serve()
    assert capsys.readouterr().err == ""
    assert status("evil.example:8000") == 421
