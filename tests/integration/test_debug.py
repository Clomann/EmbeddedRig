"""The debug capability through embedded-debugger-mcp (decision 0006), against a fake of it
(``embeddedrig.testing.fake_embedded_debugger_mcp``, its tools' texts at the submodule's commit)
on dummy-device: one session through the MCP tools, the pytest plugin and the CLI, the mode
switch for a debugger outside EmbeddedRig, and what is refused while a debugger has the target.

The core is halted in a fault, the dummy firmware's precise bus fault (test_elf_tools.py): its
fault status registers and the stacked exception frame are in the fake's memory. With the
firmware's release ELF, ``debug_fault`` must decode it as ``fault_decode`` decodes the log.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import sys
import threading
import time

import pytest
import test_elf_tools
from helpers import REPO_PROFILES
from test_elf_tools import SRC

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.cli.main import main
from embeddedrig.frontends.pytest_plugin import BenchTarget, OperationFailed
from embeddedrig.simulators.dummy_device.image import build_image
from embeddedrig.testing.fake_embedded_debugger_mcp import install_fake_embedded_debugger_mcp

firmware_elf = test_elf_tools.firmware_elf  # the release ELF, downloaded once

TARGET = "dummy-device"
GDB = "127.0.0.1:3333"  # the profile's gdb block: the dummy bench's probe, port 3333
HANDLER = 0x080222C4  # z_arm_fault in the release ELF, where the core halted
EXC_RETURN = 0xFFFFFFF9  # back to thread mode on MSP
MSP = 0x2000FF80
MARKER = 0x0803C343  # version_marker in the release ELF
VERSION = b"DUMMYFW_VERSION=0.3.0\0"
SCB = {0x00: 0x410FC241, 0x04: 0x00000803, 0x28: 0x00008200, 0x2C: 0x40000000, 0x34: 0x20030000, 0x38: 0x20030000}
# r0-r3, r12, lr, pc, xpsr as the core stacked them: strcmp's load faulted, called from dummy_set_mode
FRAME = (0x20030000, 0x0803A4C4, 0, 0, 0, 0x08020B0F, 0x08020704, 0x61000000)


def _core() -> dict:
    scb = bytearray(0x3C)
    for offset, value in SCB.items():
        struct.pack_into("<I", scb, offset, value)
    return {
        "running": True,
        "registers": {"pc": hex(HANDLER), "sp": hex(MSP), "lr": hex(EXC_RETURN)},
        "memory": {"0xE000ED00": scb.hex(), hex(MSP): struct.pack("<8I", *FRAME).hex(), hex(MARKER): VERSION.hex()},
    }


@pytest.fixture
def debugger(tmp_path, monkeypatch):
    bindir = install_fake_embedded_debugger_mcp(tmp_path / "bin", {GDB: _core()})
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


def _running(debugger) -> bool:
    return json.loads((debugger / "cores.json").read_text())[GDB]["running"]


def _calls(debugger) -> list[dict]:
    return [json.loads(line) for line in (debugger / "calls.jsonl").read_text().splitlines()]


def test_a_debug_session_through_mcp_the_fixture_and_the_cli(
    mcp, lab, profiles, env, state_dir, debugger, tmp_path, monkeypatch, capsys
):
    start = lab.journal_read(limit=1).data["end"]

    # MCP: attaching halts the core, and the session stays across calls
    attached = mcp("debug_attach", target=TARGET)
    assert attached["ok"], attached
    assert attached["summary"] == f"{TARGET}: attached to the core at {GDB}, halted at 0x080222c4, SIGTRAP"
    assert attached["data"]["state"] == "halted" and attached["data"]["lr"] == "0xfffffff9"
    assert mcp("target_describe", target=TARGET)["data"]["debug"] == {"mode": "managed", "attached": ["-"]}
    registers = mcp("debug_registers", target=TARGET)["data"]["registers"]
    assert registers == {"pc": "0x080222c4", "sp": "0x2000ff80", "lr": "0xfffffff9"}
    memory = mcp("debug_read_memory", target=TARGET, address=hex(MARKER), size=len(VERSION))
    assert memory["ok"] and memory["data"]["hex"] == VERSION.hex(), memory
    assert memory["data"]["text"] == "DUMMYFW_VERSION=0.3.0."
    fault = mcp("debug_fault", target=TARGET)
    assert fault["summary"] == f"{TARGET}: BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC 0x080222c4"
    assert [(f["fault"], f["bit"]) for f in fault["data"]["faults"]] == [("BusFault", "PRECISERR"), ("HardFault", "FORCED")]
    assert fault["data"]["evidence"]["flags"] == ["PRECISERR", "BFARVALID", "FORCED"]
    assert "no ELF for this core: the exception frame was not unwound" in fault["warnings"]

    # the debugger's own tools, in the same session: reads go through, writes need the profile
    status = mcp("debug_call", target=TARGET, tool="get_status")
    assert status["ok"] and status["data"]["parsed"] == {
        "state": "halted", "pc": HANDLER, "sp": MSP, "halt_reason": "SIGTRAP"}, status
    assert "- PC: 0x080222C4" in status["data"]["text"]
    write = mcp("debug_call", target=TARGET, tool="write_memory", args={"address": "0x20000000", "data": "00"})
    assert write["error"]["code"] == "safety_refused" and write["error"]["details"]["operation"] == "debug.write_memory"
    own = mcp("debug_call", target=TARGET, tool="connect", args={"probe_selector": "auto", "target_chip": "x"})
    assert own["error"]["code"] == "not_supported" and "debug_attach" in own["error"]["details"]["hint"]

    # while attached, nothing pulls the core away; another session doesn't get the target
    image = tmp_path / "image.bin"
    image.write_bytes(build_image("1.0.0"))
    for refused in (mcp("flash", target=TARGET, image=str(image)), mcp("reset", target=TARGET)):
        assert refused["error"]["code"] == "target_busy" and refused["error"]["details"]["hint"] == "debug_detach first"
    other = Lab(profiles, env=env, state_dir=state_dir, holder="other-session")
    assert other.debug_attach(TARGET).error["code"] == "target_busy"
    other.close()

    detached = mcp("debug_detach", target=TARGET)
    assert detached["summary"] == f"{TARGET}: detached from the core, the core runs" and _running(debugger)
    assert mcp("debug_status", target=TARGET)["error"]["code"] == "invalid_argument"  # no session any more

    # pytest: a session in a with block
    target = BenchTarget(lab, TARGET)
    with target.debug() as debug:
        assert debug.attached["pc"] == "0x080222c4" and not _running(debugger)
        assert debug.registers()["lr"] == EXC_RETURN
        assert debug.read_memory(MARKER, len(VERSION)) == VERSION
        assert debug.call("get_status")["parsed"]["state"] == "halted"
        assert debug.resume()["state"] == "running" and _running(debugger)
        running = debug.status()
        assert (running["state"], running["pc"], running["halt_reason"]) == ("running", None, None)
        with pytest.raises(OperationFailed) as refused:
            debug.registers()
        assert refused.value.code == "tool_failed" and "halt it first" in str(refused.value)
        assert debug.halt()["halt_reason"] == "SIGINT (interrupted)"
    assert _running(debugger)

    # the CLI: one process, one session
    assert lab.release(TARGET).ok
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    capsys.readouterr()
    steps = ["status", "regs", "mem", hex(MARKER), str(len(VERSION)), "fault", "call", "get_status", "{}"]
    assert main(["--profiles", str(profiles), "debug", TARGET, *steps]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith(f"{TARGET}: ")]
    assert lines == [
        f"{TARGET}: attached to the core at {GDB}, halted at 0x080222c4, SIGTRAP",
        f"{TARGET}: halted at 0x080222c4, SIGTRAP",
        f"{TARGET}: pc 0x080222c4, sp 0x2000ff80, lr 0xfffffff9",
        f"{TARGET}: 22 byte(s) at 0x0803c343: 44 55 4d 4d 59 46 57 5f 56 45 52 53 49 4f 4e 3d ...",
        f"{TARGET}: BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC 0x080222c4",
        f"{TARGET}: get_status: Debug Session Status",
        f"{TARGET}: detached from the core, the core runs",
    ]
    assert main(["--profiles", str(profiles), "debug", TARGET, "call", "write_memory"]) == 1
    assert "not allowed by the target profile" in capsys.readouterr().out

    # every session went through the layers: the debugger's config from the profile's safety,
    # connected to the gdb block's server, and the journal replays it through the plugin
    calls = _calls(debugger)
    starts = [c for c in calls if "start" in c]
    assert len(starts) == 4 and all(s["start"][0] == "--config" for s in starts)
    assert all("allow_memory_write = false" in s["config"] and "allow_flash_erase = false" in s["config"] for s in starts)
    connects = [c["args"] for c in calls if c.get("tool") == "connect"]
    assert {(c["backend"], c["openocd_address"], c["halt_after_connect"]) for c in connects} == {("gdb", GDB, True)}
    assert not any(c.get("tool") == "write_memory" for c in calls)

    export = mcp("journal_export", target=TARGET, since=start)["data"]
    steps = [line.strip() for line in export["code"].splitlines() if line.strip().startswith(("debug", "target.debug"))]
    assert steps[:9] == [
        "debug = target.debug()",
        "debug.registers()",
        'debug.read_memory("0x803c343", 22)',
        "debug.fault()",
        'debug.call("get_status")',
        "debug.detach()",
        "debug = target.debug()",
        "debug.registers()",
        'debug.read_memory(134464323, 22)',
    ]
    assert {(s["op"], s["reason"].split(" (")[0]) for s in export["skipped"]} >= {
        ("debug_call", "failed on the bench or the call"), ("flash", "failed on the bench or the call")}

    # without the binary the capability says what's missing
    monkeypatch.setenv("PATH", os.defpath)
    capability = lab.describe_target(TARGET).data["capabilities"]["debug"]
    assert capability["selected"] is None
    assert "executable 'embedded-debugger-mcp' not found on PATH (build it in third_party" in capability["rejected"][0]["reason"]
    assert lab.debug_attach(TARGET).error["code"] == "no_driver_available"


def test_direct_mode_keeps_the_lease_for_another_debugger(profiles, env, state_dir, debugger, tmp_path, monkeypatch, capfd):
    image = tmp_path / "image.bin"
    image.write_bytes(build_image("1.0.0"))
    lab = Lab(profiles, env=env, state_dir=state_dir, holder="mcp-session", lease_idle_s=0.2)
    assert lab.debug_attach(TARGET).ok and not _running(debugger)

    direct = lab.debug_mode(TARGET, "direct")
    assert direct.ok and direct.data["gdb"] == {"-": GDB}, direct
    assert _running(debugger)  # our session detached: the GDB server is free for the IDE's GDB
    time.sleep(0.6)  # longer than the idle timeout: the lease stays all the same
    for refused in (lab.flash(TARGET, image=str(image)), lab.reset(TARGET), lab.debug_attach(TARGET)):
        assert refused.error["code"] == "target_busy", refused
        assert refused.error["details"]["hint"] == "debug_mode managed once that debugger is done"
    other = Lab(profiles, env=env, state_dir=state_dir, holder="other-session")
    seen = other.describe_target(TARGET).data
    assert seen["debug"] == {"mode": "direct", "attached": None} and seen["lease"]["holder"] == "mcp-session"
    assert other.flash(TARGET, image=str(image)).error["code"] == "target_busy"

    assert lab.debug_mode(TARGET, "managed").ok
    assert lab.flash(TARGET, image=str(image)).ok
    assert other.describe_target(TARGET).data["debug"]["mode"] == "managed"
    lab.close()

    # the CLI holds direct mode while a command runs (an IDE's debug session), then lets go
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    describe = [sys.executable, "-m", "embeddedrig.frontends.cli.main", "--profiles", str(profiles), "--json", "describe", TARGET]
    assert main(["--profiles", str(profiles), "debug-mode", TARGET, "direct", "--", *describe]) == 0
    out = capfd.readouterr()
    seen = json.loads(out.out)["data"]
    assert seen["debug"]["mode"] == "direct" and seen["lease"]["held_here"] is False
    assert f"{TARGET}: direct debug mode, the GDB server(s) {GDB} are free" in out.err
    assert other.flash(TARGET, image=str(image)).ok  # released
    other.close()


def test_status_memory_and_fault_with_the_cores_elf(debugger, env, state_dir, tmp_path, firmware_elf):
    """A/B: the same fault from the core and from the log (test_elf_tools.py), with the ELF."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / f"{TARGET}.yaml"
    path.write_text(path.read_text().replace("port: 3333 }", f"port: 3333, elf: '{firmware_elf}' }}"))
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
    try:
        attached = lab.debug_attach(TARGET)
        assert attached.ok and attached.data["pc_location"]["symbol"] == "z_arm_fault", attached
        memory = lab.debug_read_memory(TARGET, hex(MARKER), len(VERSION))
        assert memory.data["location"]["symbol"] == "version_marker" and " at 0x0803c343 in version_marker+0x0: 44 55" in memory.summary

        fault = lab.debug_fault(TARGET)
        assert fault.summary == (
            f"{TARGET}: BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC 0x08020704 in strcmp+0x0, "
            "called from dummy_set_mode+0x8 (device.c:45)"), fault
        caller = fault.data["lr"]["caller"]
        assert (caller["symbol"], caller["file"], caller["line"]) == ("dummy_set_mode", f"{SRC}/dummy-firmware/app/src/device.c", 45)
        frames = [(f["role"], f["pc"], f["location"]["symbol"]) for f in fault.data["evidence"]["frames"]]
        assert frames == [("faulting-pc", "0x08020704", "strcmp"), ("caller-lr", "0x08020b0f", "dummy_set_mode"),
                          ("current-pc", "0x080222c4", "z_arm_fault")]
        assert fault.data["evidence"]["in_exception"] is True
        unwind = [c for c in _calls(debugger) if c.get("tool") == "unwind_exception"]
        assert unwind and unwind[0]["args"]["elf_path"] == str(firmware_elf)

        # breakpoints at symbols: FILE:SYMBOL picks one of two static handlers, +OFFSET goes into one
        ambiguous = lab.debug_breakpoint(TARGET, "handler")
        assert ambiguous.error["code"] == "invalid_argument", ambiguous
        assert ambiguous.error["details"]["candidates"] == ["rest.c:handler at 0x08020e04", "iap.c:handler at 0x08021028"]
        rest = lab.debug_breakpoint(TARGET, "rest.c:handler")
        assert rest.summary == f"{TARGET}: breakpoint at 0x08020e04 in handler+0x0 (rest.c:96)", rest
        inside = lab.debug_breakpoint(TARGET, "dummy_set_mode+0x8")
        assert (inside.data["address"], inside.data["location"]["symbol"]) == ("0x08020b0c", "dummy_set_mode")
        data = lab.debug_breakpoint(TARGET, "version_marker")
        assert data.error["code"] == "invalid_argument" and "is data (rodata), not code" in data.summary, data
        listed = lab.debug_breakpoint(TARGET, action="list").data["breakpoints"]
        assert [(b["address"], b["location"]["symbol"]) for b in listed] == [
            ("0x08020b0c", "dummy_set_mode"), ("0x08020e04", "handler")]
        assert json.loads((debugger / "cores.json").read_text())[GDB]["breakpoints"] == ["0x08020B0C", "0x08020E04"]
    finally:
        lab.close()


def _cli(profiles, env, state_dir, monkeypatch, capsys, *steps: str) -> tuple[int, list[str]]:
    """``embeddedrig debug TARGET STEP ...`` in this process: its exit code and result lines."""
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    capsys.readouterr()
    code = main(["--profiles", str(profiles), "debug", TARGET, *steps])
    return code, [line for line in capsys.readouterr().out.splitlines() if line.startswith(f"{TARGET}: ")]


def _hit_when_running(debugger, address: int) -> threading.Thread:
    """What a GDB server reports when the core gets to a breakpoint, as soon as the core runs
    with one at ``address``: the fake executes nothing, so the hit comes from outside."""
    def hit() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = json.loads((debugger / "cores.json").read_text())
            core = state[GDB]
            if core["running"] and f"0x{address:08X}" in core.get("breakpoints", []):
                core.update(running=False, halt_reason="SIGTRAP (hardware breakpoint)")
                core["registers"]["pc"] = hex(address)
                (debugger / "cores.json").write_text(json.dumps(state))
                return
            time.sleep(0.02)

    thread = threading.Thread(target=hit, daemon=True)
    thread.start()
    return thread


def test_run_control_through_mcp_the_fixture_and_the_cli(
    mcp, lab, profiles, env, state_dir, debugger, monkeypatch, capsys
):
    """Step 2 of the debug operations, from every access point: a breakpoint, resume, wait for
    the hit, one instruction on, clear; and what a running core refuses."""
    start = lab.journal_read(limit=1).data["end"]
    here = 0x08020E04  # a breakpoint's address (rest.c's handler in the release ELF)

    # MCP
    assert mcp("debug_attach", target=TARGET)["ok"]
    stepped = mcp("debug_step", target=TARGET)
    assert stepped["summary"] == f"{TARGET}: stepped, halted at 0x080222c6, SIGTRAP", stepped
    assert stepped["data"]["pc"] == "0x080222c6"
    set_ = mcp("debug_breakpoint", target=TARGET, at=hex(here))
    assert set_["summary"] == f"{TARGET}: breakpoint at 0x08020e04", set_
    assert set_["data"]["breakpoints"] == [{"address": "0x08020e04", "location": None}]
    no_elf = mcp("debug_breakpoint", target=TARGET, at="dummy_set_mode")
    assert no_elf["error"]["code"] == "invalid_argument" and "has no ELF" in no_elf["summary"], no_elf
    listed = mcp("debug_breakpoint", target=TARGET, action="list")
    assert listed["summary"] == f"{TARGET}: 1 breakpoint(s): 0x08020e04", listed
    hit = _hit_when_running(debugger, here)
    assert mcp("debug_resume", target=TARGET)["ok"]
    waited = mcp("debug_wait", target=TARGET, timeout=5)
    hit.join()
    assert waited["summary"] == f"{TARGET}: halted at 0x08020e04, SIGTRAP (hardware breakpoint)", waited
    assert mcp("debug_step", target=TARGET)["data"]["pc"] == "0x08020e06"
    cleared = mcp("debug_breakpoint", target=TARGET, action="clear")
    assert cleared["summary"] == f"{TARGET}: cleared 1 breakpoint(s)" and cleared["data"]["breakpoints"] == []
    # running: steps and breakpoints need the core halted; waiting ends with a timeout
    assert mcp("debug_resume", target=TARGET)["ok"]
    for refused in (mcp("debug_step", target=TARGET), mcp("debug_breakpoint", target=TARGET, at=hex(here))):
        assert refused["error"]["code"] == "tool_failed" and "halt it first" in refused["summary"], refused
    timeout = mcp("debug_wait", target=TARGET, timeout=0.3)
    assert timeout["error"]["code"] == "timeout", timeout
    assert timeout["summary"] == f"{TARGET}: the core still runs after 0.3 s"
    assert mcp("debug_halt", target=TARGET)["ok"] and mcp("debug_detach", target=TARGET)["ok"]

    # pytest
    with BenchTarget(lab, TARGET).debug() as debug:
        assert debug.step()["pc"] == "0x08020e08"
        assert debug.breakpoint(here + 0x10)["address"] == "0x08020e14"
        hit = _hit_when_running(debugger, here + 0x10)
        debug.resume()
        assert debug.wait()["pc"] == "0x08020e14"
        hit.join()
        assert debug.breakpoint(here + 0x10, "clear")["breakpoints"] == []

    # the CLI: one session, the hit while it waits
    assert lab.release(TARGET).ok
    hit = _hit_when_running(debugger, here)
    code, lines = _cli(profiles, env, state_dir, monkeypatch, capsys,
                       "step", "break", hex(here), "breaks", "resume", "wait", "5", "step", "clear", hex(here))
    hit.join()
    assert code == 0 and lines == [
        f"{TARGET}: attached to the core at {GDB}, halted at 0x08020e14, SIGTRAP",
        f"{TARGET}: stepped, halted at 0x08020e16, SIGTRAP",
        f"{TARGET}: breakpoint at 0x08020e04",
        f"{TARGET}: 1 breakpoint(s): 0x08020e04",
        f"{TARGET}: the core runs",
        f"{TARGET}: halted at 0x08020e04, SIGTRAP (hardware breakpoint)",
        f"{TARGET}: stepped, halted at 0x08020e06, SIGTRAP",
        f"{TARGET}: cleared the breakpoint at 0x08020e04",
        f"{TARGET}: detached from the core, the core runs",
    ], lines

    # every breakpoint went to the debugger as a hardware breakpoint at its address, and the
    # journal replays the session through the plugin
    calls = [(c["tool"], c["args"].get("address")) for c in _calls(debugger)
             if c.get("tool") in ("set_breakpoint", "clear_breakpoint")]
    assert calls == [("set_breakpoint", "0x08020E04"), ("clear_breakpoint", "0x08020E04"),
                     ("set_breakpoint", "0x08020E04"),  # refused: the core ran
                     ("set_breakpoint", "0x08020E14"), ("clear_breakpoint", "0x08020E14"),
                     ("set_breakpoint", "0x08020E04"), ("clear_breakpoint", "0x08020E04")]
    export = mcp("journal_export", target=TARGET, since=start)["data"]["code"]
    steps = [line.strip() for line in export.splitlines() if line.strip().startswith("debug.")]
    assert steps[:8] == [
        "debug.step()",
        'debug.breakpoint("0x8020e04")',
        'debug.breakpoint(action="list")',
        "debug.resume()",
        "debug.wait(timeout=5.0)",
        "debug.step()",
        'debug.breakpoint(action="clear")',
        "debug.resume()",
    ], steps
