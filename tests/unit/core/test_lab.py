import pathlib
import socket
import textwrap

import pytest

from embeddedrig.core.host import HostContext
from embeddedrig.core.lab import Lab

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[3] / "profiles"
CTX = HostContext(os="darwin", which=lambda exe: None)


@pytest.fixture
def lab():
    return Lab(REPO_PROFILES, ctx=CTX, env={})


def test_list_targets(lab):
    r = lab.list_targets()
    assert r.ok
    assert [t["name"] for t in r.data["targets"]] == ["dummy-device", "dummy-firmware-renode", "zephyr-shell-renode"]
    assert any("DUMMY_DEVICE_CONSOLE_PTY" in w for w in r.warnings)


def test_bench_status_unknown_bench(lab):
    r = lab.bench_status("garage")
    assert not r.ok and r.error["code"] == "config_error"
    assert r.summary == "unknown bench 'garage' (benches: dummy, renode)"


def test_bench_status_probes_ports_and_endpoints(tmp_path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    existing = tmp_path / "fake-tty"
    existing.touch()
    (tmp_path / "benches").mkdir()
    (tmp_path / "benches/b.yaml").write_text(textwrap.dedent(f"""
        bench: b
        resources:
          up:      {{ type: network_endpoint, host: 127.0.0.1, port: {port} }}
          tty:     {{ type: serial_port, path: "{existing}" }}
          gone:    {{ type: serial_port, path: "{tmp_path / 'nope'}" }}
          nobe:    {{ type: debug_probe, backend: jlink }}
          mystery: {{ type: thermometer }}
    """))
    try:
        r = Lab(tmp_path, ctx=CTX, env={}).bench_status()
    finally:
        server.close()
    s = {k: v["status"] for k, v in r.data["benches"]["b"].items()}
    assert s == {"up": "ok", "tty": "ok", "gone": "unavailable", "nobe": "unknown", "mystery": "unknown"}


def test_registry_info(lab):
    r = lab.registry_info()
    assert "dummy" in [b["name"] for b in r.data["backends"]]
