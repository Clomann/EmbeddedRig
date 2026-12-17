import pathlib
import socket
import textwrap

import pytest

from embedmcp.core.host import HostContext
from embedmcp.core.lab import Lab

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[3] / "profiles"
CTX = HostContext(os="darwin", which=lambda exe: None)


@pytest.fixture
def lab():
    return Lab(REPO_PROFILES, ctx=CTX, env={})


def test_list_targets(lab):
    r = lab.list_targets()
    assert r.ok
    assert [t["name"] for t in r.data["targets"]] == ["dummy-device"]
    assert any("DUMMY_DEVICE_CONSOLE_PTY" in w for w in r.warnings)


def test_describe_dummy_target_explains_missing_implementations(lab):
    r = lab.describe_target("dummy-device")
    assert r.ok, r.summary
    caps = r.data["capabilities"]
    assert caps["flash"]["selected"] == "dummy"
    assert caps["reset"] == {"via": "flash", "selected": "dummy", "source": "explicit", "rejected": []}
    # not implemented yet: the factory says why
    assert caps["build"]["selected"] is None
    assert caps["build"]["rejected"][0]["reason"].startswith("not installed")
    assert caps["update"]["selected"] is None
    rest = r.data["interfaces"]["rest"]
    assert not rest["usable"] and "transport 'http' unavailable" in rest["problem"]
    assert {o["name"] for o in r.data["operations"]} == {"get_version", "get_status", "set_mode", "measurement"}
    assert r.data["default_interface"] == "rest"
    assert "capabilities and" in r.summary and any("build" in w for w in r.warnings)


def test_unknown_target_is_a_failed_result_with_hint(lab):
    r = lab.describe_target("dummy-devise")
    assert not r.ok
    assert r.error["code"] == "unknown_target"
    assert "did you mean dummy-device" in r.summary


def test_bench_status_dummy(lab):
    r = lab.bench_status("dummy")
    res = r.data["benches"]["dummy"]
    assert res["uart-con"]["status"] == "unresolved"
    assert res["probe"]["status"] == "ok"
    assert res["dut-net"]["status"] in ("ok", "unavailable")


def test_bench_status_unknown_bench(lab):
    r = lab.bench_status("garage")
    assert not r.ok and r.error["code"] == "config_error"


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
    assert [b["name"] for b in r.data["backends"]] == ["dummy"]
