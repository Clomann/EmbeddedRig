"""embeddedrig command-line entry point.

Each run is its own process: it leases the target for the duration of the command and
releases it at exit, so a command fails with ``target_busy`` while an MCP session holds the
target. Steps that depend on each other (send then expect, reset then wait for the banner)
are options of one command.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from embeddedrig import __version__
from embeddedrig.core.config.loader import default_profile_folders, profile_folders
from embeddedrig.core.lab import Lab
from embeddedrig.core.results import Result


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="embeddedrig", description="Embedded integration test automation")
    p.add_argument("--version", action="version", version=f"embeddedrig {__version__}")
    p.add_argument(
        "--profiles", type=profile_folders, metavar="DIR[:DIR...]",
        help="profiles folder, or several like PATH: the first with a name wins "
        "(default: $EMBEDDEDRIG_PROFILES, ./profiles or the examples in the package)",
    )
    p.add_argument("--json", action="store_true", help="print the full result as JSON")
    sub = p.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    serve.add_argument(
        "--lease-idle",
        type=float,
        default=300.0,
        metavar="SECONDS",
        help="release a target after this long without operations (default: 300; 0: never)",
    )
    serve.add_argument("--host", default="127.0.0.1", help="for streamable-http (default: 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8000, help="for streamable-http (default: 8000)")
    serve.add_argument("--allowed-host", action="append", default=[], metavar="NAME",
                       help="for streamable-http: also accept requests to this host name (repeatable; "
                       "local names and the address of --host always)")
    sub.add_parser("targets", help="list targets")
    describe = sub.add_parser("describe", help="describe a target")
    describe.add_argument("target")
    status = sub.add_parser("bench-status", help="check bench resources")
    status.add_argument("bench", nargs="?", help="a bench, or a target for the resources it uses (default: all benches)")
    sub.add_parser("registry", help="list installed implementations")
    sub.add_parser("profiles", help="show the loaded profiles after validation and expansion")
    sub.add_parser("leases", help="show who holds each target and bench resource")
    journal = sub.add_parser("journal", help="show recent operations on the bench")
    journal.add_argument("--target")
    journal.add_argument("--limit", type=int, default=20)
    export = sub.add_parser(
        "journal-export", help="write the journaled operations on a target as a pytest file to stdout"
    )
    export.add_argument("target")
    export.add_argument("--since", type=int, help="journal cursor to start after")
    export.add_argument("--holder", help="only this holder's operations (see: embeddedrig journal)")

    build = sub.add_parser("build", help="build the target's firmware")
    build.add_argument("target")
    build.add_argument("--variant")
    flash = sub.add_parser("flash", help="flash an image (default: the last build's)")
    flash.add_argument("target")
    flash.add_argument("--image", help="artifact name or file path")
    flash.add_argument("--slot", help="for a target with several flash slots, e.g. one per core: which one")
    flash.add_argument("--erase", action="store_true", help="erase the whole flash first (needs safety allow)")
    flash.add_argument("--yes", action="store_true", help="confirm a dangerous step such as --erase")
    flash.add_argument("--no-verify", dest="verify", action="store_false")
    _wait_option(flash)
    update = sub.add_parser("update", help="update the device through its own update path")
    update.add_argument("target")
    update.add_argument("--image", help="artifact name or file path (default: the last build's)")
    update.add_argument("--version", help="version the device must run afterwards")
    test = sub.add_parser("test", help="run one of the target's bench suites")
    test.add_argument("target")
    test.add_argument("--suite", help="suite name from the target profile (default: its only one)")
    test.add_argument("-k", dest="filter", help="pytest -k expression")
    test.add_argument("--image", help="the image under test")
    test.add_argument("--baseline", help="the image the bench returns to, for A/B tests")
    hold = sub.add_parser(
        "hold",
        help="keep the target's lease while another tool runs: embeddedrig hold TARGET -- COMMAND ...",
        description="Lease the target, run COMMAND on this terminal's stdin and stdout (an MCP "
        "server over stdio works through it), release the lease when it exits. Exits with "
        "COMMAND's exit code.",
    )
    hold.add_argument("target")
    hold.add_argument("held", nargs=argparse.REMAINDER, metavar="COMMAND", help="the command, after --")
    dbg = sub.add_parser(
        "debug",
        help="debug a core in one session: embeddedrig debug TARGET STEP ...",
        description="Attach the debugger to the core (halts it), run the steps in order, stop at the "
        "first that fails, and detach (the core runs on). Steps: status, halt, resume, step (one "
        "instruction), regs, fault, mem ADDRESS SIZE, break AT and clear AT (a breakpoint at an "
        "address or a symbol of the core's ELF), breaks (list them), wait SECONDS (until the core "
        "halts), call TOOL [JSON] (one of the debugger's own tools, JSON its arguments).",
    )
    dbg.add_argument("target")
    dbg.add_argument("steps", nargs="+", metavar="STEP")
    dbg.add_argument("--core", help="for a target with several cores: which one")
    dbg.add_argument("--yes", action="store_true", help="confirm a call that writes (the profile must allow it)")
    mode = sub.add_parser(
        "debug-mode",
        help="free the GDB servers for another debugger: embeddedrig debug-mode TARGET direct [-- COMMAND ...]",
        description="direct: lease the target, detach EmbeddedRig's debugger and refuse flash, reset and "
        "power, while COMMAND runs (e.g. an IDE's GDB session) or until Ctrl-C; then back to managed "
        "and release. The mode ends with this process's lease. managed: report the mode.",
    )
    mode.add_argument("target")
    mode.add_argument("mode", choices=["managed", "direct"])
    mode.add_argument("held", nargs=argparse.REMAINDER, metavar="COMMAND", help="for direct: the command, after --")
    reset = sub.add_parser("reset", help="reset the target, optionally wait for console output")
    reset.add_argument("target")
    reset.add_argument("--kind", choices=["hard", "soft", "halt"], default="hard")
    _wait_option(reset)
    _expect_options(reset)
    power = sub.add_parser("power", help="switch the target's power, optionally wait for console output")
    power.add_argument("target")
    power.add_argument("switch", choices=["on", "off", "cycle", "measure"], metavar="on|off|cycle|measure")
    power.add_argument("--duration", type=float, default=0.0, metavar="SECONDS",
                       help="for measure: how long; without it, one reading")
    power.add_argument("--off-time", type=float, default=1.0, metavar="SECONDS",
                       help="for cycle: how long the power stays off (default: 1)")
    _wait_option(power)
    _expect_options(power)
    state = sub.add_parser("ensure-state", help="bring the target into a named state")
    state.add_argument("target")
    state.add_argument("state")
    state.add_argument("--force", action="store_true", help="run the steps even if the state was reached")

    capture = sub.add_parser("capture", help="record wired signals with the logic analyzer and measure them")
    capture.add_argument("target")
    capture.add_argument("signals", nargs="+", metavar="SIGNAL")
    _recording_options(capture)
    measure = sub.add_parser(
        "measure", help="frequency, period, duty cycle, pulse widths, edges and levels of wired signals"
    )
    measure.add_argument("target")
    measure.add_argument("signals", nargs="+", metavar="SIGNAL")
    measure.add_argument("--quantity", action="append", dest="quantities", metavar="Q",
                         help="frequency, period, duty_cycle, pulse_width, edges or levels (repeatable; default: all)")
    _recording_options(measure, existing=True)
    decode = sub.add_parser(
        "decode", help="decode a protocol on wired signals: decode TARGET uart rx=UART_TX baud=9600"
    )
    decode.add_argument("target")
    decode.add_argument("protocol", help="uart, spi, i2c or can")
    decode.add_argument("settings", nargs="*", metavar="KEY=VALUE", help="lines (rx=SIGNAL) and options (baud=9600)")
    decode.add_argument("--max-frames", type=int, default=100)
    _recording_options(decode, existing=True)

    elf = sub.add_parser("elf", help="read a firmware ELF: symbols, memory use, a fault dump (no target needed)")
    elf_actions = elf.add_subparsers(dest="elf_action", required=True)
    symbolize = elf_actions.add_parser("symbolize", help="addresses to function, file and line")
    symbolize.add_argument("addresses", nargs="+", metavar="ADDRESS", help="hex, e.g. 0x08001234")
    _elf_options(symbolize)
    size = elf_actions.add_parser("size", help="flash and RAM use, largest symbols")
    _elf_options(size)
    size.add_argument("--top", type=int, default=20, help="largest symbols to list (default: 20)")
    size.add_argument("--filter", help="only symbols whose name matches this regex")
    size.add_argument("--memory", metavar="REGION", help="only symbols in this memory region, e.g. ram")
    fault = elf_actions.add_parser("fault", help="decode a Cortex-M fault dump from a log")
    fault.add_argument("log", nargs="?", type=Path, help="file with the dump (default: stdin)")
    _elf_options(fault)

    console = sub.add_parser("console", help="send to, read or wait on the target's console")
    console.add_argument("target")
    actions = console.add_subparsers(dest="action", required=True)
    send = actions.add_parser("send", help="send a line, optionally wait for the reply")
    send.add_argument("data")
    send.add_argument("--no-newline", dest="newline", action="store_false")
    _expect_options(send)
    expect = actions.add_parser("expect", help="wait for a pattern in new output")
    expect.add_argument("pattern")
    expect.add_argument("--timeout", type=float, default=5.0)
    read = actions.add_parser("read", help="print what the console sends during a while")
    read.add_argument("--duration", type=float, default=1.0)

    gpio = sub.add_parser("gpio", help="press a button, read or set a pin that is wired to the target")
    gpio.add_argument("target")
    gpio.add_argument("signal", help="its name in the target's wiring")
    gpio.add_argument("level", nargs="?", choices=["high", "low", "release"], help="without it, the level is read")
    gpio.add_argument("--pulse", type=float, metavar="SECONDS", help="only for this long; without it, a line that can be "
                      "released goes back when this command ends")

    call = sub.add_parser("call", help="run an operation of the device API: call TARGET set_rate hz=10")
    call.add_argument("target")
    call.add_argument("op", metavar="OPERATION", help="describe TARGET lists them")
    call.add_argument("args", nargs="*", metavar="NAME=VALUE", help="its arguments")
    call.add_argument("--via", metavar="INTERFACE", help="default: the target's default interface")
    call.add_argument("--wait", type=float, metavar="SECONDS", help="repeat until the device answers, at most this long")

    can = sub.add_parser("can", help="send, read or wait for frames on the target's CAN bus")
    can.add_argument("target")
    actions = can.add_subparsers(dest="action", required=True)
    send = actions.add_parser("send", help="send frames, optionally wait for one")
    send.add_argument("frames", nargs="+", metavar="FRAME", help="as for cansend: 123#DEADBEEF")
    send.add_argument("--count", type=int, default=1, help="send them this many times")
    send.add_argument("--interval", type=float, default=0.0, metavar="MS", help="time from one frame to the next")
    send.add_argument("--expect", metavar="PATTERN", help="then wait for a frame, e.g. 7E8#0162*")
    send.add_argument("--timeout", type=float, default=5.0)
    expect = actions.add_parser("expect", help="wait for a frame")
    expect.add_argument("pattern", help="7E8, 7E8#0162?? or 7E8#0162*")
    expect.add_argument("--timeout", type=float, default=5.0)
    read = actions.add_parser("read", help="print the frames received during a while")
    read.add_argument("--duration", type=float, default=1.0)
    read.add_argument("--match", action="append", metavar="PATTERN", help="only frames like this (repeatable)")
    return p


def _elf_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--elf", help="the ELF: a path, or a build artifact name of --target")
    p.add_argument("--target", help="take the target's ELF (profile gdb block, else its build's elf artifact)")
    p.add_argument("--core", help="for a target with several cores: which one")


def _recording_options(p: argparse.ArgumentParser, existing: bool = False) -> None:
    """How to record; with ``existing``, also a recorded capture and a window in it instead."""
    if existing:
        p.add_argument("--capture", metavar="FILE", help="an earlier capture (its file) instead of a new one")
        p.add_argument("--start", type=float, help="window start in seconds (default: the capture's)")
        p.add_argument("--end", type=float, help="window end in seconds (default: the capture's)")
    p.add_argument("--duration", type=float, default=0.1, help="seconds (default: 0.1)")
    p.add_argument("--rate", type=int, help="sample rate in Hz (default: the analyzer's)")
    p.add_argument("--trigger", metavar="SIGNAL", help="start at an edge of this signal")
    p.add_argument("--edge", choices=["rising", "falling"], default="rising")
    p.add_argument("--pre", type=float, default=0.0, help="seconds to keep before the trigger")
    p.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for the trigger")


def _recording(args: argparse.Namespace) -> tuple[object, ...]:
    return (args.duration, args.rate, args.trigger, args.edge, args.pre, args.timeout)


def _setting(text: str) -> tuple[str, object]:
    """``key=value``; the value as JSON if it parses (numbers, true), else as text."""
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise SystemExit(f"error: expected KEY=VALUE, got {text!r}")
    try:
        return key, json.loads(value)
    except ValueError:
        return key, value


def _wait_option(p: argparse.ArgumentParser) -> None:
    p.add_argument("--wait", type=float, dest="wait_s", metavar="SECONDS",
                   help="then wait, at most this long, until the device answers its interface's health request")


def _expect_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--expect", metavar="PATTERN", help="then wait for this regex on the console")
    p.add_argument("--timeout", type=float, default=5.0, help="for --expect (default: 5 s)")


def _print(result: Result, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(("" if result.ok else "error: ") + result.summary)
        if hint := ((result.error or {}).get("details") or {}).get("hint"):
            print(f"  hint: {hint}")
        for w in result.warnings:
            print(f"  warning: {w}")
        if result.data is not None:
            print(json.dumps(result.data, indent=2))
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from embeddedrig.frontends.mcp_server.server import run

    profiles = args.profiles or default_profile_folders()
    if args.command == "serve":
        run(profiles, args.transport, args.lease_idle or None, args.host, args.port, args.allowed_host)
        return 0
    lab = Lab(profiles)
    try:
        return _run(lab, args)
    finally:
        lab.close()


def _run(lab: Lab, args: argparse.Namespace) -> int:
    out = args.json
    if args.command == "targets":
        return _print(lab.list_targets(), out)
    if args.command == "describe":
        return _print(lab.describe_target(args.target), out)
    if args.command == "bench-status":
        return _print(lab.bench_status(args.bench), out)
    if args.command == "registry":
        return _print(lab.registry_info(), out)
    if args.command == "profiles":
        return _print(lab.profiles_info(), out)
    if args.command == "leases":
        return _print(lab.lease_status(), out)
    if args.command == "journal":
        return _print_journal(lab.journal_read(limit=args.limit, target=args.target), out)
    if args.command == "journal-export":
        return _print_export(lab.journal_export(args.target, args.since, args.holder), out)
    if args.command == "build":
        return _print(lab.build(args.target, args.variant), out)
    if args.command == "flash":
        return _print(lab.flash(args.target, args.image, args.erase, args.verify, args.yes, args.wait_s, args.slot), out)
    if args.command == "update":
        return _print(lab.device_update(args.target, args.image, args.version), out)
    if args.command == "test":
        result = lab.test_run(args.target, args.suite, args.filter, args.image, args.baseline)
        failed = bool(result.ok and (result.data["failed"] or result.data["error"]))
        return _print(result, out) or int(failed)
    if args.command == "hold":
        return _hold(lab, args)
    if args.command == "debug":
        return _debug(lab, args)
    if args.command == "debug-mode":
        return _debug_mode(lab, args)
    if args.command == "ensure-state":
        return _print(lab.ensure_state(args.target, args.state, args.force), out)
    if args.command == "capture":
        return _print(
            lab.signal_capture(
                args.target, args.signals, args.duration, args.rate, args.trigger, args.edge, args.pre, args.timeout
            ),
            out,
        )
    if args.command == "elf":
        return _elf(lab, args)
    if args.command == "measure":
        return _print(
            lab.signal_measure(
                args.target, args.signals, args.quantities, args.capture, args.start, args.end, *_recording(args)
            ),
            out,
        )
    if args.command == "decode":
        decoder = {"protocol": args.protocol, **dict(_setting(s) for s in args.settings)}
        return _print(
            lab.signal_decode(
                args.target, [decoder], args.capture, args.start, args.end, args.max_frames, *_recording(args)
            ),
            out,
        )
    if args.command == "reset":
        return _then_expect(lab, args, lab.reset(args.target, args.kind, args.wait_s))
    if args.command == "power" and args.switch == "measure":
        return _print(lab.power_measure(args.target, args.duration), out)
    if args.command == "power":
        return _then_expect(lab, args, lab.power(args.target, args.switch, args.off_time, args.wait_s))
    if args.command == "call":
        return _call(lab, args)
    if args.command == "gpio":
        if args.level is None:
            return _print(lab.gpio_get(args.target, args.signal), out)
        return _print(lab.gpio_set(args.target, args.signal, args.level, args.pulse), out)
    if args.command == "can":
        return _can(lab, args)
    if args.action == "send":
        return _then_expect(lab, args, lab.console_send(args.target, args.data, args.newline))
    if args.action == "expect":
        lab.console_read(args.target)  # open the console; wait for output from now on
        return _print(lab.console_expect(args.target, args.pattern, args.timeout), out)
    first = lab.console_read(args.target)
    if not first.ok:
        return _print(first, out)
    time.sleep(args.duration)
    result = lab.console_read(args.target)
    if out or not result.ok:
        return _print(result, out)
    print(str(first.data["text"]) + str(result.data["text"]), end="")
    return 0


def _call(lab: Lab, args: argparse.Namespace) -> int:
    """An argument declared as a string stays one, e.g. a Wi-Fi password of digits."""
    declared = lab.operation_args(args.target, args.op)
    values: dict[str, object] = {}
    for text in args.args:
        key, value = _setting(text)
        values[key] = text.partition("=")[2] if declared.get(key, {}).get("type") == "string" else value
    if args.wait is None:
        result = lab.device_call(args.target, args.op, values, args.via)
    else:
        result = lab.device_wait(args.target, args.op, values, args.via, args.wait)
    return _print(result, args.json)


def _can(lab: Lab, args: argparse.Namespace) -> int:
    if args.action == "send":
        result = lab.can_send(args.target, args.frames, args.count, args.interval)
        if not result.ok or args.expect is None:
            return _print(result, args.json)
        return _print(lab.can_expect(args.target, args.expect, args.timeout), args.json)
    first = lab.can_read(args.target)  # open the bus; frames from now on count
    if not first.ok:
        return _print(first, args.json)
    if args.action == "expect":
        return _print(lab.can_expect(args.target, args.pattern, args.timeout), args.json)
    time.sleep(args.duration)
    result = lab.can_read(args.target, first.data["start"], args.match, max_frames=sys.maxsize)
    if args.json or not result.ok:
        return _print(result, args.json)
    for frame in result.data["frames"]:
        print(f"({frame['t']:.6f}) {frame['frame']}")
    return 0


def _elf(lab: Lab, args: argparse.Namespace) -> int:
    where = (args.target, args.core, args.elf)
    if args.elf_action == "symbolize":
        return _print(lab.elf_symbolize(args.addresses, *where), args.json)
    if args.elf_action == "size":
        return _print(lab.elf_size_report(*where, args.top, args.filter, args.memory), args.json)
    text = args.log.read_text(errors="replace") if args.log else sys.stdin.read()
    return _print(lab.fault_decode(text, *where), args.json)


def _hold(lab: Lab, args: argparse.Namespace) -> int:
    """stdout belongs to the held command, so this prints only failures, to stderr."""
    command = args.held[1:] if args.held[:1] == ["--"] else args.held
    result = lab.hold(args.target, command)
    if not result.ok:
        print(f"error: {result.summary}", file=sys.stderr)
        return 1
    code = int(result.data["exit_code"])
    return code if code >= 0 else 128 - code  # killed by a signal: like a shell


_DEBUG_STEPS = {"status": "debug_status", "halt": "debug_halt", "resume": "debug_resume",
                "step": "debug_step", "regs": "debug_registers", "fault": "debug_fault"}


def _debug_steps(steps: list[str]) -> list[tuple[str, dict[str, object]]]:
    """``STEP ...`` as (operation, arguments); ``mem`` takes two words, ``break``, ``clear`` and
    ``wait`` one, ``call`` one or two."""
    out: list[tuple[str, dict[str, object]]] = []
    words = list(steps)
    while words:
        step = words.pop(0)
        if step in _DEBUG_STEPS:
            out.append((_DEBUG_STEPS[step], {}))
        elif step == "mem" and len(words) >= 2:
            address, size = words.pop(0), words.pop(0)
            if not size.isdigit():
                raise SystemExit(f"error: mem ADDRESS SIZE: {size!r} is not a size")
            out.append(("debug_read_memory", {"address": address, "size": int(size)}))
        elif step in ("break", "clear") and words:
            out.append(("debug_breakpoint", {"at": words.pop(0), "action": "set" if step == "break" else "clear"}))
        elif step == "breaks":
            out.append(("debug_breakpoint", {"action": "list"}))
        elif step == "wait" and words:
            seconds = words.pop(0)
            try:
                out.append(("debug_wait", {"timeout_s": float(seconds)}))
            except ValueError:
                raise SystemExit(f"error: wait SECONDS: {seconds!r} is not a number") from None
        elif step == "call" and words:
            tool = words.pop(0)
            call_args = None
            if words and words[0].startswith("{"):
                try:
                    call_args = json.loads(words.pop(0))
                except ValueError as exc:
                    raise SystemExit(f"error: call {tool}: the arguments are not JSON: {exc}") from None
            out.append(("debug_call", {"tool": tool, "args": call_args}))
        else:
            known = ", ".join([*_DEBUG_STEPS, "mem ADDRESS SIZE", "break AT", "clear AT", "breaks", "wait SECONDS",
                               "call TOOL [JSON]"])
            raise SystemExit(f"error: unknown or incomplete debug step {step!r} (steps: {known})")
    return out


def _debug(lab: Lab, args: argparse.Namespace) -> int:
    steps = _debug_steps(args.steps)
    results = [lab.debug_attach(args.target, args.core)]
    for op, step_args in steps:
        if not results[-1].ok:
            break
        if op == "debug_call":
            step_args = {**step_args, "confirm": args.yes}
        results.append(getattr(lab, op)(args.target, core=args.core, **step_args))
    if results[0].ok:
        results.append(lab.debug_detach(args.target, args.core))
    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        for r in results:
            _print(r, False)
    return 0 if all(r.ok for r in results) else 1


def _debug_mode(lab: Lab, args: argparse.Namespace) -> int:
    """direct: like hold, stdout belongs to the command; the mode's messages go to stderr."""
    command = args.held[1:] if args.held[:1] == ["--"] else args.held
    if args.mode == "managed" and command:
        raise SystemExit("error: a command runs in direct mode only")
    result = lab.debug_mode(args.target, args.mode)
    if args.mode == "managed" or not result.ok:
        return _print(result, args.json)
    print(result.summary, file=sys.stderr)
    code = 0
    try:
        if command:
            held = lab.hold(args.target, command)
            code = int(held.data["exit_code"]) if held.ok else 1
            code = code if code >= 0 else 128 - code
        else:
            print("Ctrl-C ends direct mode", file=sys.stderr)
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
    finally:
        back = lab.debug_mode(args.target, "managed")
        print(back.summary if back.ok else f"error: {back.summary}", file=sys.stderr)
    return code or (0 if back.ok else 1)


def _print_journal(result: Result, as_json: bool) -> int:
    if as_json or not result.ok:
        return _print(result, as_json)
    for e in result.data["entries"]:
        stamp = time.strftime("%H:%M:%S", time.localtime(e["time"]))
        mark = "ok  " if e["ok"] else "FAIL"
        print(f"{stamp} {mark} {e['holder']:<20} {e['op']:<14} {e['summary']}")
    return 0


def _print_export(result: Result, as_json: bool) -> int:
    """The pytest source on stdout, so it can go to a file; what was left out on stderr."""
    if as_json or not result.ok:
        return _print(result, as_json)
    sys.stdout.write(result.data["code"])
    for s in result.data["skipped"]:
        print(f"left out: {s['op']}: {s['reason']}", file=sys.stderr)
    return 0


def _then_expect(lab: Lab, args: argparse.Namespace, result: Result) -> int:
    if not result.ok or not args.expect:
        return _print(result, args.json)
    _print(result, args.json)
    return _print(lab.console_expect(args.target, args.expect, args.timeout), args.json)


if __name__ == "__main__":
    sys.exit(main())
