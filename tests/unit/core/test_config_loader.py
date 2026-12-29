import pathlib
import textwrap

import pytest

from embeddedrig.core.config import load_profiles
from embeddedrig.core.config.models import BenchProfile, CapabilitySpec, TargetProfile
from embeddedrig.core.factory import Registry
from embeddedrig.device.api.providers.yaml_provider import YamlApiProvider

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[3] / "profiles"


@pytest.fixture
def registry():
    reg = Registry()
    reg.register("api_providers", "yaml", YamlApiProvider)
    return reg


def write(root: pathlib.Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


def test_repo_dummy_profiles_load_cleanly(registry):
    ps = load_profiles(REPO_PROFILES, registry, env={})
    assert ps.errors == []
    assert ps.target_problems == {}
    t = ps.targets["dummy-device"]
    assert t.default_interface == "rest"
    assert set(t.interfaces) == {"rest", "test_api"}
    assert t.capabilities["reset"].via == "flash"
    assert t.capabilities["update"].params["interface"] == "rest"
    assert "dummy-device" in ps.apis
    # the simulator's pty paths are only known at runtime
    assert any("DUMMY_DEVICE_CONSOLE_PTY" in w for w in ps.warnings)


def test_env_expansion_with_default(tmp_path, registry):
    write(tmp_path, "benches/b.yaml", """
        bench: b
        resources:
          uart: { type: serial_port, path: "${PORT}" }
          net:  { type: network_endpoint, host: "${HOST:-127.0.0.1}" }
    """)
    ps = load_profiles(tmp_path, registry, env={"PORT": "/dev/cu.x"})
    res = ps.benches["b"].resources
    assert res["uart"].params["path"] == "/dev/cu.x"
    assert res["net"].params["host"] == "127.0.0.1"
    assert ps.warnings == []


def test_broken_references_are_reported_per_target(tmp_path, registry):
    write(tmp_path, "benches/b.yaml", "bench: b\nresources: { uart: { type: serial_port } }\n")
    write(tmp_path, "targets/t.yaml", """
        target: t
        board: missing-board
        bench: b
        api: missing-api
        uses: { console_port: uart }
        capabilities:
          console: { driver: serial-console, resource: console_port }
          flash:   { driver: dummy, resource: probe }
          reset:   { via: debug }
        interfaces:
          rest: { transport: http, protocol: rest-json, resource: net }
          default: ble
        wiring:
          PWM: { la: saleae.ch0 }
    """)
    ps = load_profiles(tmp_path, registry, env={})
    assert ps.errors == []
    problems = ps.target_problems["t"]
    assert "board 'missing-board' not found" in problems
    assert "api 'missing-api' not found" in problems
    assert any("capabilities.flash: resource 'probe'" in p for p in problems)
    assert any("capabilities.reset: via 'debug'" in p for p in problems)
    assert any("interfaces.rest: resource 'net'" in p for p in problems)
    assert any("interfaces.default: 'ble'" in p for p in problems)
    assert any("wiring.PWM.la: resource 'saleae'" in p for p in problems)
    assert not any("capabilities.console" in p for p in problems)  # alias resolved via uses


def test_bad_files_do_not_hide_good_ones(tmp_path, registry):
    write(tmp_path, "boards/good.yaml", "board: good\n")
    write(tmp_path, "boards/bad.yaml", "board: [unclosed\n")
    write(tmp_path, "boards/list.yaml", "- a\n")
    write(tmp_path, "boards/dup.yaml", "board: good\n")
    write(tmp_path, "apis/x.yaml", "api: x\nprovider: openapi\n")
    ps = load_profiles(tmp_path, registry, env={})
    assert "good" in ps.boards
    joined = "\n".join(ps.errors)
    assert "boards/bad.yaml: invalid YAML" in joined
    assert "boards/list.yaml: expected a mapping" in joined
    assert "duplicate board 'good'" in joined
    assert "API provider 'openapi' not installed (installed: yaml)" in joined


def test_first_folder_wins(tmp_path, registry):
    own, shipped = tmp_path / "own", tmp_path / "shipped"
    write(own, "boards/b.yaml", "board: b\nmcu: { name: mine }\n")
    write(own, "boards/twice.yaml", "board: b\n")
    write(shipped, "boards/b.yaml", "board: b\nmcu: { name: theirs }\n")
    write(shipped, "boards/c.yaml", "board: c\n")
    ps = load_profiles([own, tmp_path / "nope", shipped], registry, env={})
    assert ps.boards["b"].mcu == {"name": "mine"} and "c" in ps.boards
    assert ps.origins["boards/b"] == own and ps.origins["boards/c"] == shipped
    # twice in one folder is a mistake, and a missing folder does not hide the others
    assert len(ps.errors) == 2
    assert f"{own / 'boards/twice.yaml'}: duplicate board 'b'" in ps.errors[0] and "nope" in ps.errors[1]


def test_missing_root_is_an_error(tmp_path, registry):
    ps = load_profiles(tmp_path / "nope", registry, env={})
    assert ps.errors and "not found" in ps.errors[0]


def test_via_cannot_be_combined_with_driver():
    with pytest.raises(ValueError, match="via"):
        CapabilitySpec(via="flash", driver="x")


def test_target_requires_board_and_bench():
    with pytest.raises(ValueError):
        TargetProfile.model_validate({"target": "t"})


def test_an_instrument_powered_on_demand_names_a_power_switch_of_its_bench():
    la = {"type": "logic_analyzer", "power": {"switch": "la-power"}}
    switch = {"type": "power_switch", "backend": "command"}
    bench = BenchProfile(bench="b", resources={"la": la, "la-power": switch})
    assert bench.resources["la"].power.idle_off == 300.0
    with pytest.raises(ValueError, match="is not a power_switch resource of this bench"):
        BenchProfile(bench="b", resources={"la": la, "la-power": {"type": "serial_port"}})
    with pytest.raises(ValueError, match="is not a power_switch resource"):
        BenchProfile(bench="b", resources={"la": la})
    with pytest.raises(ValueError, match="can't be powered on demand itself"):
        BenchProfile(bench="b", resources={"la": la, "la-power": {**switch, "power": {"switch": "la"}}})
    with pytest.raises(ValueError, match="greater than 0"):
        BenchProfile(bench="b", resources={"la": {**la, "power": {"switch": "la-power", "idle_off": 0}},
                                           "la-power": switch})


def test_a_mistyped_key_is_reported_and_the_rest_still_works(tmp_path, registry):
    write(tmp_path, "boards/board.yaml", "board: board\n")
    write(tmp_path, "benches/b.yaml", "bench: b\nresource: {}\nresources: { probe: { type: debug_probe, any: 1 } }\n")
    write(tmp_path, "targets/t.yaml", """
        target: t
        board: board
        bench: b
        capabilites: {}
        capabilities: { flash: { driver: dummy, resource: probe, of_the_driver: 1 } }
        gdb: { cm7: { resource: probe, prot: 3334 } }
        safety: { alow: [flash.erase_all] }
        states: { app: [reset.hard, reset.hrd] }
        tests: { bench: { path: tests, timout: 5 } }
    """)
    ps = load_profiles(tmp_path, registry, env={})
    assert ps.errors == [] and ps.targets["t"].capabilities["flash"].params == {"of_the_driver": 1}
    assert ps.warnings == ["benches/b.yaml: unknown key 'resource' is ignored, did you mean 'resources'?"]
    assert ps.target_problems["t"] == [
        "unknown key 'capabilites' is ignored, did you mean 'capabilities'?",
        "tests.bench: unknown key 'timout' is ignored, did you mean 'timeout'?",
        "safety: unknown key 'alow' is ignored, only 'allow' is known",
        "states.app: unknown state step 'reset.hrd'",
        "gdb.cm7: unknown key 'prot' is ignored, did you mean 'port'?",
    ]


def test_a_setting_its_driver_doesnt_know_is_reported(tmp_path, registry):
    says = type("Says", (), {"SETTINGS": frozenset({"baud"}), "RESOURCE_SETTINGS": frozenset({"device_id"})})
    registry.register("backends", "says", says)
    registry.register("backends", "silent", type("Silent", (), {}))
    registry.register("transports", "serial", type("Serial", (), {"SETTINGS": frozenset({"baud"})}))
    registry.register("protocols", "text", type("Text", (), {"SETTINGS": frozenset({"timeout"})}))
    write(tmp_path, "boards/board.yaml", "board: board\n")
    write(tmp_path, "benches/b.yaml", """
        bench: b
        resources:
          la: { type: logic_analyzer, backend: says, device: 7 }
          any: { type: logic_analyzer, backend: silent, device: 7 }
    """)
    write(tmp_path, "targets/t.yaml", """
        target: t
        board: board
        bench: b
        capabilities:
          console: { driver: says, baudrate: 9600, eol: "\\n" }     # eol is the core's
          logic: { resource: la, rate: 5 }                         # its resource's backend
          flash: { driver: silent, baudrate: 9600 }
          power: { driver: not-installed, baudrate: 9600 }
        interfaces:
          cmd: { transport: serial, protocol: text, baud: 9600, timeout: 1, time_out: 2 }
    """)
    ps = load_profiles(tmp_path, registry, env={})
    assert ps.warnings == ["benches/b.yaml: resources.la: unknown key 'device' isn't one of says, did you mean 'device_id'?"]
    assert ps.target_problems["t"] == [
        "capabilities.console: unknown key 'baudrate' isn't one of says, did you mean 'baud'?",
        "capabilities.logic: unknown key 'rate' isn't one of says",
        "interfaces.cmd: unknown key 'time_out' isn't one of serial and text, did you mean 'timeout'?",
    ]


def test_old_names_still_work_and_are_reported(tmp_path, registry):
    write(tmp_path, "boards/board.yaml", "board: board\n")
    write(tmp_path, "benches/b.yaml", "bench: b\n")
    write(tmp_path, "targets/t.yaml", """
        target: t
        board: board
        bench: b
        capabilities:
          console: { driver: serial_console }
          reset: { prefer: [serial_console, other] }
        states: { boot: [reset.hard, gpio.set: { signal: BOOT0, level: low, pulse_s: 0.1 }] }
        tests: { bench: { path: tests, timeout_s: 5 } }
    """)
    ps = load_profiles(tmp_path, registry, env={})
    t = ps.targets["t"]
    assert t.capabilities["console"].driver == "serial-console"
    assert t.capabilities["reset"].prefer == ["serial-console", "other"]
    assert t.states["boot"][1] == {"gpio.set": {"signal": "BOOT0", "level": "low", "pulse": 0.1}}
    assert t.tests["bench"].timeout == 5
    old = "the old name works until 1.0"
    assert ps.target_problems["t"] == [
        f"capabilities.console.driver: 'serial_console' is called 'serial-console' now; {old}",
        f"capabilities.reset.prefer: 'serial_console' is called 'serial-console' now; {old}",
        f"tests.bench: 'timeout_s' is called 'timeout' now; {old}",
        f"states.boot: gpio.set: 'pulse_s' is called 'pulse' now; {old}",
    ]
