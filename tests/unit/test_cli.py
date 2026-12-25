import json
import pathlib

from embeddedrig.frontends.cli.main import main

PROFILES = str(pathlib.Path(__file__).resolve().parents[2] / "profiles")


def test_targets(capsys):
    assert main(["--profiles", PROFILES, "targets"]) == 0
    assert "dummy-device" in capsys.readouterr().out


def test_describe_json(capsys):
    assert main(["--profiles", PROFILES, "--json", "describe", "dummy-device"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["name"] == "dummy-device" and "capabilities" in out["data"]


def test_unknown_target_exit_code(capsys):
    assert main(["--profiles", PROFILES, "describe", "nope"]) == 1
    assert capsys.readouterr().out.startswith("error: unknown target")


def test_registry(capsys):
    assert main(["--profiles", PROFILES, "registry"]) == 0
    assert "dummy" in capsys.readouterr().out
