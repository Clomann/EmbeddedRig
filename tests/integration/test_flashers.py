"""A/B over flashers: the same build, flash, boot and update flow through the dummy driver,
probe-rs, a tool described in the profile, OpenOCD run per operation and a running OpenOCD. The tools are the simulator's fake
executables and its fake OpenOCD Tcl port, so the real backends build and send their
commands."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.cli.main import main
from embeddedrig.simulators.dummy_device.fake_tools import ToolError
from embeddedrig.simulators.dummy_device.openocd_server import OpenOcdServer

FLASHERS = {
    "dummy": {"driver": "dummy", "resource": "probe"},
    "probe-rs": {"driver": "probe-rs", "resource": "probe"},
    "cli-tool": {"driver": "cli-tool", "resource": "probe", "exe": "probe-rs", "verifies": True, "commands": {
        "flash": ["{exe}", "download", "--chip", "{chip}", "--binary-format", "bin", "--base-address", "{base_address}", "{image}"],
        "verify": ["{exe}", "verify", "--chip", "{chip}", "--binary-format", "bin", "--base-address", "{base_address}", "{image}"],
        "reset_hard": ["{exe}", "reset", "--chip", "{chip}"]}},
    "openocd": {"driver": "openocd", "resource": "probe", "target_cfg": "target/dummy.cfg"},
    "openocd-server": {"driver": "openocd", "resource": "ocd"},
}
NO_BANK = {"driver": "openocd", "resource": "ocd-no-bank"}
# A running OpenOCD on the bench, reached over its Tcl port.
OCD_RESOURCE = {"type": "debug_probe", "backend": "openocd", "host": "127.0.0.1", "port": "${DUMMY_DEVICE_OPENOCD_PORT}"}


@pytest.fixture
def fake_tools(sim, tmp_path, monkeypatch):
    bindir = sim.install_fake_tools(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


@pytest.fixture
def ocd_without_target():
    """A running OpenOCD whose probe doesn't reach the target, as after a power cut."""
    def probe(cmd, **args):
        raise ToolError("Fail reading CTRL/STAT register. Force reconnect")

    server = OpenOcdServer(probe)
    server.start()
    yield server
    server.close()


@pytest.fixture
def ocd_without_bank(sim):
    """A running OpenOCD without a flash bank at the image's address: ``program`` writes nothing and
    warns; only its verify step fails."""
    warnings = ["** Programming Started **", "no flash bank found for address 0x08100000",
                "no flash bank found for address 0x081063e8", "** Programming Finished **"]

    def probe(cmd, **args):
        if cmd == "flash":
            for line in warnings:
                server.openocd.log(line)
        elif cmd == "info":  # 'program ... verify' compares
            mismatch = ["** Verify Started **", "checksum mismatch - attempting binary compare"]
            raise ToolError("\n".join(warnings + mismatch))
        else:
            reply = sim.probe.dispatch({"cmd": cmd, **args})
            if not reply["ok"]:
                raise ToolError(reply["error"])
        return {}

    server = OpenOcdServer(probe)
    server.start()
    yield server
    server.close()


@pytest.fixture(params=sorted(FLASHERS))
def profiles(request, tmp_path, fake_tools, ocd_without_target, ocd_without_bank):
    """The repo profiles with the dummy target's flash capability set to one flasher."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(path.read_text())
    data["capabilities"]["flash"] = FLASHERS.get(request.param, NO_BANK)
    path.write_text(yaml.safe_dump(data))
    bench = root / "benches" / "dummy.yaml"
    data = yaml.safe_load(bench.read_text())
    data["resources"]["ocd"] = OCD_RESOURCE
    data["resources"]["ocd-no-target"] = {**OCD_RESOURCE, "port": ocd_without_target.port}
    data["resources"]["ocd-no-bank"] = {**OCD_RESOURCE, "port": ocd_without_bank.port}
    bench.write_text(yaml.safe_dump(data))
    return root


def tool_calls(bindir) -> list[list[str]]:
    log = bindir / "calls.jsonl"
    if not log.exists():
        return []
    return [[c["tool"], *c["args"]] for c in map(json.loads, log.read_text().splitlines())]


def flasher_of(profiles) -> dict:
    return yaml.safe_load((profiles / "targets" / "dummy-device.yaml").read_text())["capabilities"]["flash"]


def test_flash_boot_and_update(mcp, profiles, fake_tools):
    flasher = flasher_of(profiles)
    described = mcp("target_describe", target="dummy-device")["data"]["capabilities"]
    assert described["flash"]["selected"] == flasher["driver"]

    first = mcp("ensure_state", target="dummy-device", state="app")
    assert first["ok"], first
    forced = mcp("ensure_state", target="dummy-device", state="app", force=True)
    assert [s["skipped"] for s in forced["data"]["steps"] if s["step"] == "flash.ensure_image"] == [True]

    assert mcp("build", target="dummy-device", variant="v2")["ok"]
    flashed = mcp("flash", target="dummy-device")
    assert flashed["ok"] and flashed["data"]["running"] is True and flashed["data"]["verified"], flashed
    # it runs the new firmware without a reset by hand; OpenOCD's 'program' leaves it halted
    assert mcp("console_expect", target="dummy-device", pattern=r"ready \(fw 2\.0\.0\)", timeout=3)["ok"]

    calls = tool_calls(fake_tools)
    if flasher["driver"] == "dummy" or flasher["resource"] == "ocd":
        assert calls == []
    elif flasher["driver"] == "probe-rs":
        download = next(c for c in calls if c[1] == "download")
        assert download[:9] == ["probe-rs", "download", "--chip", "DUMMY0001", "--verify", "--binary-format",
                                "bin", "--base-address", "0x8000000"]
        assert {c[1] for c in calls} == {"download", "verify", "reset"}
        assert calls[-1][1] == "reset"  # after the download, which verifies
    elif flasher["driver"] == "cli-tool":
        assert next(c for c in calls if c[1] == "download")[:8] == [
            "probe-rs", "download", "--chip", "DUMMY0001", "--binary-format", "bin", "--base-address", "0x8000000"]
        assert calls[-1] == ["probe-rs", "reset", "--chip", "DUMMY0001"]
    else:
        assert {tuple(c[:5]) for c in calls} == {("openocd", "-f", "interface/stlink.cfg", "-f", "target/dummy.cfg")}
        program = next(c[-1] for c in calls if c[-1].startswith("program "))
        assert program.startswith("program {") and program.endswith("} 0x8000000 verify exit")
        assert calls[-1][-3:] == ["reset run", "-c", "shutdown"]


@pytest.mark.parametrize("profiles", ["openocd", "probe-rs"], indirect=True)
def test_tool_errors_and_missing_tools(mcp, profiles, fake_tools, monkeypatch):
    driver = yaml.safe_load((profiles / "targets" / "dummy-device.yaml").read_text())["capabilities"]["flash"]["driver"]
    out = mcp("reset", target="dummy-device", kind="halt")
    if driver == "probe-rs":
        assert out["error"]["code"] == "not_supported"  # probe-rs has no reset-and-halt
    else:
        assert out["ok"], out

    corrupt = fake_tools.parent / "corrupt.hex"
    corrupt.write_text(":00000001FF\n")
    out = mcp("flash", target="dummy-device", image=str(corrupt))
    assert out["error"]["code"] == "tool_failed"
    assert out["error"]["details"]["exit_code"] == 1 and out["error"]["details"]["command"][0].endswith(driver)

    monkeypatch.setenv("PATH", os.defpath)
    caps = mcp("target_describe", target="dummy-device")["data"]["capabilities"]
    assert caps["flash"]["selected"] is None
    assert f"executable '{driver}' not found" in caps["flash"]["rejected"][0]["reason"]


@pytest.mark.parametrize("profiles", ["openocd-server"], indirect=True)
def test_running_openocd(mcp, profiles, sim, monkeypatch):
    """A running OpenOCD needs no executable, keeps running, and refuses while GDB is attached;
    bench status tells one that reaches the target from one whose probe doesn't."""
    monkeypatch.setenv("PATH", os.defpath)
    assert mcp("target_describe", target="dummy-device")["data"]["capabilities"]["flash"]["selected"] == "openocd"
    status = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]
    assert status["ocd"]["status"] == "ok"
    assert status["ocd-no-target"]["status"] == "unavailable"
    assert status["ocd-no-target"]["detail"].endswith(
        "answers, but doesn't reach the target through its probe: Fail reading CTRL/STAT register. Force reconnect")
    assert mcp("ensure_state", target="dummy-device", state="app")["ok"]
    assert mcp("reset", target="dummy-device", kind="halt")["ok"]
    assert sim.device.info()["state"] == "halted"

    sim.openocd.variables["bench_gdb_attached"] = "1"
    out = mcp("reset", target="dummy-device")
    assert out["error"]["code"] == "target_busy", out
    assert "restart OpenOCD" in out["error"]["details"]["hint"]  # for when nobody is attached
    assert sim.device.info()["state"] == "halted"  # the debug session was left alone
    sim.openocd.variables["bench_gdb_attached"] = "0"
    assert mcp("reset", target="dummy-device")["ok"]

    corrupt = profiles.parent / "corrupt.hex"
    corrupt.write_text(":00000001FF\n")
    out = mcp("flash", target="dummy-device", image=str(corrupt))
    assert out["error"]["code"] == "tool_failed"
    assert "reads only raw .bin images" in out["error"]["message"]
    assert out["error"]["details"]["command"][0].startswith("program {")

    sim.openocd.close()
    out = mcp("reset", target="dummy-device")
    assert out["error"]["code"] in ("resource_unavailable", "no_driver_available"), out


@pytest.mark.parametrize("profiles", ["openocd-without-bank"], indirect=True)
@pytest.mark.parametrize("verify", [True, False])
def test_flash_outside_the_flash_banks(mcp, profiles, sim, tmp_path, verify):
    """OpenOCD skips what no flash bank covers: a failure with and without the verify step, and
    the error names the cause, not the checksum mismatch it ends in."""
    image = tmp_path / "cm4.bin"
    image.write_bytes(b"\x00" * 64)
    out = mcp("flash", target="dummy-device", image=str(image), verify=verify)
    assert out["error"]["code"] == "tool_failed", out
    assert "openocd flash failed: no flash bank found for address 0x08100000, 0x081063e8" in out["summary"]
    assert "DUAL_BANK" in out["error"]["details"]["hint"]
    assert "** Programming Finished **" in out["error"]["details"]["output"]


@pytest.mark.parametrize("profiles", ["openocd-without-bank"], indirect=True)
def test_a_failed_flash_lets_the_target_run(mcp, profiles, sim, tmp_path, monkeypatch):
    """``program`` halts the target first. Failed, it is let go again, and the error says so, or
    that it may still be halted. The error stays the flash's own."""
    image = tmp_path / "cm4.bin"
    image.write_bytes(b"\x00" * 64)
    failed = mcp("flash", target="dummy-device", image=str(image))
    assert failed["summary"].startswith("openocd flash failed: no flash bank"), failed
    assert failed["summary"].endswith("(the target was reset and runs)")
    assert failed["error"]["details"]["running"] is True
    assert mcp("device_wait", target="dummy-device", op="get_version", via="rest", timeout=5)["ok"]

    reset = sim.device.reset

    def only_halts(kind: str) -> None:
        if kind != "halt":
            raise ValueError("no reset line")
        reset(kind)

    monkeypatch.setattr(sim.device, "reset", only_halts)
    failed = mcp("flash", target="dummy-device", image=str(image))
    assert failed["summary"].startswith("openocd flash failed: no flash bank"), failed
    assert "the target may still be halted: openocd reset_hard failed: no reset line" in failed["summary"]
    assert failed["error"]["details"]["running"] is False and sim.device.info()["state"] == "halted"


def test_an_image_per_core(env, tmp_path, state_dir, monkeypatch, capsys):
    """A target with two flash slots: each image goes to its own address, by slot or file name, and
    a raw binary that fits neither is refused instead of landing in the first core's. The probe
    tool is a script that logs its arguments: the simulator has one core."""
    log, tool = tmp_path / "log", tmp_path / "openocd"
    tool.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    tool.chmod(0o755)
    images = {n: tmp_path.resolve() / n for n in ("cm7.bin", "cm4.bin", "cm4.elf", "other.bin")}
    for image in images.values():
        image.write_bytes(b"\x00" * 16)
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(path.read_text())
    data["capabilities"]["flash"] = {
        "driver": "openocd", "resource": "probe", "exe": str(tool), "target_cfg": "target/dummy.cfg", "slots": {
            "cm7": {"base_address": 0x08020000, "image": str(images["cm7.bin"])},
            "cm4": {"base_address": 0x08100000, "image": str(images["cm4.bin"])}}}
    data["states"]["cm4"] = [{"flash.ensure_image": {"slot": "cm4"}}]
    path.write_text(yaml.safe_dump(data))

    def ran(command: str) -> list[str]:
        """What the tool was told to ``program`` or ``verify_image`` since the last look."""
        found = re.findall(rf"{command} {{{re.escape(str(tmp_path.resolve()))}/(\S+)}} (0x\w+)?", log.read_text())
        log.write_text("")
        return [" ".join(f).strip() for f in found]

    log.touch()
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
    try:
        slots = lab.describe_target("dummy-device").data["capabilities"]["flash"]["slots"]
        assert slots["cm4"] == {"base_address": "0x8100000", "image": str(images["cm4.bin"])}
        flash = lab.flash("dummy-device", slot="cm4")
        assert flash.ok and flash.data["slot"] == "cm4" and "flashed cm4.bin to cm4" in flash.summary, flash
        assert ran("program") == ["cm4.bin 0x8100000"]
        assert lab.flash("dummy-device", str(images["cm7.bin"])).data["slot"] == "cm7"
        assert lab.flash("dummy-device", str(images["other.bin"]), slot="cm4").ok
        assert lab.flash("dummy-device", str(images["cm4.elf"])).ok  # carries its addresses
        assert ran("program") == ["cm7.bin 0x8020000", "other.bin 0x8100000", "cm4.elf"]
        assert lab.ensure_state("dummy-device", "cm4").ok
        assert ran("verify_image") == ["cm4.bin 0x8100000"]

        for args in ({"image": str(images["other.bin"])}, {}, {"slot": "cm5"}):
            refused = lab.flash("dummy-device", **args)
            assert refused.error["code"] == "invalid_argument", refused
            assert refused.error["details"]["available"] == ["cm4", "cm7"] and "cm4, cm7" in refused.summary
        assert ran("program") == []
    finally:
        lab.close()

    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    assert main(["--profiles", str(root), "flash", "dummy-device", "--slot", "cm7"]) == 0, capsys.readouterr().out
    assert ran("program") == ["cm7.bin 0x8020000"]


@pytest.mark.parametrize("own_usb", [False, True])
def test_flash_through_the_consoles_serial_port(own_usb, env, sim, fake_tools, tmp_path, state_dir):
    """A UART bootloader's tool opens the port that the console and an interface use: they let go of
    it for flash, reset and the image check, and work again afterwards, also when the tool failed. The
    tool is a script that locks the port as esptool does, then flashes the simulator. With
    ``own_usb`` the port is the chip's own, which each reset takes away for a moment."""
    port, away = tmp_path / "ttyACM-chip", ""
    if own_usb:
        port.symlink_to(env["DUMMY_DEVICE_API_PTY"])
        env = {**env, "DUMMY_DEVICE_API_PTY": str(port)}
        back = f"sleep 0.7; ln -s {os.readlink(port)} {port}"
        away = f"""
if "reset" in sys.argv:
    os.unlink({str(port)!r})
    subprocess.Popen(["sh", "-c", {back!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"""
    tool = tmp_path / "uart-tool"
    tool.write_text(f"""#!{sys.executable}
import os, subprocess, sys, serial
serial.Serial(sys.argv[1], exclusive=True)  # raises while another process or session has it{away}
os.execvp("probe-rs", ["probe-rs", *sys.argv[2:]])
""")
    tool.chmod(0o755)
    image = ["--chip", "{chip}", "--binary-format", "{binary_format}", ["--base-address", "{base_address}"], "{image}"]
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(path.read_text())
    data["capabilities"]["console"]["resource"] = "uart-api"
    data["capabilities"]["flash"] = {
        "driver": "cli-tool", "resource": "uart-api", "exe": str(tool), "commands": {
            "flash": ["{exe}", "{path}", "download", *image], "verify": ["{exe}", "{path}", "verify", *image],
            "reset_hard": ["{exe}", "{path}", "reset", "--chip", "{chip}"]}}
    data["states"]["flashed"] = ["flash.ensure_image"]
    path.write_text(yaml.safe_dump(data))
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")

    def console_answers() -> bool:
        lab.console_send("dummy-device", "version")
        return lab.console_expect("dummy-device", r"fw=\S+", timeout=3).ok

    try:
        assert lab.build("dummy-device", "v2").ok and console_answers()
        flashed = lab.flash("dummy-device", wait_s=5)
        assert flashed.ok and flashed.data["running"] and flashed.data["verified"] is False, flashed
        assert "output until it was done is not captured" in flashed.warnings[-1] and len(flashed.warnings) == 1
        assert lab.device_call("dummy-device", "get_version", via="rest").data["result"]["fw"] == "2.0.0"
        assert console_answers()
        assert lab.reset("dummy-device", wait_s=5).ok and console_answers()
        checked = lab.ensure_state("dummy-device", "flashed", force=True)
        assert checked.ok and checked.data["steps"][0]["skipped"], checked

        corrupt = tmp_path / "corrupt.hex"
        corrupt.write_text(":00000001FF\n")
        assert lab.flash("dummy-device", str(corrupt)).error["code"] == "tool_failed"
        assert lab.device_wait("dummy-device", "get_version", via="rest", timeout=5).ok  # it was reset
        assert console_answers()
    finally:
        lab.close()

    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
    try:  # an interface on the port lets go of it as well
        assert lab.device_call("dummy-device", "get_version", via="test_api").ok
        reset = lab.reset("dummy-device")
        assert reset.ok, reset
        assert not any("not captured: " in w for w in reset.warnings), reset.warnings
    finally:
        lab.close()
