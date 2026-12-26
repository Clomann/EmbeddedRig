"""Fake ``probe-rs`` and ``openocd`` executables that flash and reset the simulator.

They accept the subset of each tool's command line that embeddedrig's backends use and turn it
into probe-port requests, so the real backends run end to end without a probe. They check
what a real tool would refuse: a missing or wrong chip, a raw binary without the flash base
address, an unknown OpenOCD command.

Install wrappers named after the tools with ``install_fake_tools(dir, probe_port)`` (or
``embeddedrig-dummy-device fake-tools --dir DIR``) and put ``DIR`` first on ``PATH``. Every
call is appended to ``$DUMMY_FAKE_TOOL_LOG`` (JSON lines), when set. POSIX only.

``FakeOpenOcd`` holds the OpenOCD commands; the fake ``openocd`` executable and the fake
OpenOCD server (``openocd_server.py``) both run them.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

CHIP = "DUMMY0001"  # the part on the dummy board
FLASH_BASE = 0x08000000
TOOLS = ("probe-rs", "openocd")
_ENTRY = "import sys; from embeddedrig.simulators.dummy_device.fake_tools import main; sys.exit(main())"


class ToolError(Exception):
    pass


def _probe(cmd: str, **args: Any) -> dict[str, Any]:
    port = int(os.environ.get("DUMMY_DEVICE_PROBE_PORT", "4555"))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(json.dumps({"cmd": cmd, **args}).encode() + b"\n")
            reply = json.loads(sock.makefile().readline() or "{}")
    except (OSError, ValueError) as exc:
        raise ToolError(f"no probe found (dummy device simulator on port {port}: {exc})") from exc
    if not reply.get("ok"):
        raise ToolError(str(reply.get("error", "probe error")))
    return reply


def _read_image(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise ToolError(f"cannot read {path}: {exc.strerror or exc}") from exc


def _check_address(address: int | None) -> None:
    if address != FLASH_BASE:
        shown = "none" if address is None else hex(address)
        raise ToolError(f"raw binary needs the flash base address {FLASH_BASE:#010x}, got {shown}")


Probe = Callable[..., dict[str, Any]]


def _matches(data: bytes, probe: Probe = _probe) -> bool:
    return probe("info").get("flash_sha256") == hashlib.sha256(data).hexdigest()


# -- probe-rs ------------------------------------------------------------------------------


def _probe_rs(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="probe-rs")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    for name in ("download", "verify", "erase", "reset"):
        s = sub.add_parser(name)
        s.add_argument("--chip")
        s.add_argument("--probe")
        s.add_argument("--protocol", choices=["swd", "jtag"])
        s.add_argument("--speed", type=int)
        if name in ("download", "verify"):
            s.add_argument("--binary-format", default="elf")
            s.add_argument("--verify", action="store_true")
            s.add_argument("--base-address", type=lambda v: int(v, 0))
            s.add_argument("path")
    args = p.parse_args(argv)

    if args.command == "list":
        print("The following debug probes were found:\n[0]: Dummy Probe -- 0000:0000:FAKE0001 (dummy)")
        return 0
    if args.chip is None:
        raise ToolError("no chip given (--chip)")
    if args.chip.upper() != CHIP:
        raise ToolError(f"chip '{args.chip}' not found in the target database")
    if args.probe not in (None, "0000:0000", "0000:0000:FAKE0001"):
        raise ToolError(f"probe '{args.probe}' not found")

    if args.command in ("download", "verify"):
        if args.binary_format != "bin":
            raise ToolError(f"fake probe-rs reads only --binary-format bin, not {args.binary_format}")
        _check_address(args.base_address)
        data = _read_image(args.path)
        if args.command == "download":
            _probe("flash", data=base64.b64encode(data).decode())
            if args.verify and not _matches(data):
                raise ToolError("Verification failed")
            print(f"      Finished in 0.1s ({len(data)} bytes)", file=sys.stderr)
            return 0
        if _matches(data):
            print("Verification successful", file=sys.stderr)
            return 0
        print("Error: Verification failed: the contents of flash differ", file=sys.stderr)
        return 1
    if args.command == "erase":
        _probe("erase")
        return 0
    _probe("reset", kind="hard")
    return 0


# -- openocd -------------------------------------------------------------------------------


def tcl_words(line: str) -> list[list[str]]:
    """Split a Tcl line into commands (``;`` or newline) of words; ``{...}`` (nested) and
    ``"..."`` group."""
    commands: list[list[str]] = [[]]
    word: str | None = None
    i = 0
    while i < len(line):
        c = line[i]
        if c == "{":
            end = _close_brace(line, i)
            word = (word or "") + line[i + 1 : end]
            i = end + 1
            continue
        if c == '"':
            end = line.find('"', i + 1)
            if end < 0:
                raise ToolError("missing close-quote")
            word = (word or "") + line[i + 1 : end]
            i = end + 1
            continue
        if c.isspace() or c == ";":
            if word is not None:
                commands[-1].append(word)
                word = None
            if c in ";\n":
                commands.append([])
        else:
            word = (word or "") + c
        i += 1
    if word is not None:
        commands[-1].append(word)
    return [cmd for cmd in commands if cmd]


def _close_brace(line: str, start: int) -> int:
    depth = 0
    for i in range(start, len(line)):
        if line[i] == "{":
            depth += 1
        elif line[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ToolError("missing close-brace")


class Shutdown(Exception):
    """``shutdown``, ``exit`` or ``program ... exit``: OpenOCD would stop here."""


class FakeOpenOcd:
    """The OpenOCD commands embeddedrig's backend uses, turned into probe requests.

    ``probe(cmd, **args)`` sends one probe request and raises ``ToolError`` on failure;
    ``log(text)`` receives what OpenOCD would print. A server is ``initialized`` from the
    start; a command line run has to call ``init`` (or ``program``) first.
    """

    def __init__(self, probe: Probe, *, log: Callable[[str], None], initialized: bool = False) -> None:
        self.probe = probe
        self.log = log
        self.initialized = initialized
        self.handlers: dict[str, Callable[[list[str]], None]] = {
            "init": lambda w: setattr(self, "initialized", True),
            "adapter": lambda w: None,
            "transport": lambda w: None,
            "program": self._program,
            "verify_image": self._verify_image,
            "reset": self._reset,
            "halt": lambda w: (self._need_init(), self.probe("halt")),
            "resume": lambda w: (self._need_init(), self.probe("resume")),
            "flash": self._flash,
            "poll": self._poll,
        }

    def run(self, words: list[str]) -> None:
        """Run one command; raise ``ToolError`` as OpenOCD would fail, ``Shutdown`` to stop."""
        name, rest = words[0], words[1:]
        if name in ("shutdown", "exit"):
            raise Shutdown
        handler = self.handlers.get(name)
        if handler is None:
            raise ToolError(f'invalid command name "{name}"')
        handler(rest)

    def _need_init(self) -> None:
        if not self.initialized:
            raise ToolError("the target is not examined yet; run 'init' first")

    def _program(self, words: list[str]) -> None:
        if not words:
            raise ToolError("program: missing file")
        path, rest = words[0], words[1:]
        options = {w for w in rest if not w[:1].isdigit()}
        addresses = [int(w, 0) for w in rest if w[:1].isdigit()]
        self.initialized = True  # 'program' runs init itself
        self.probe("reset", kind="halt")  # and 'reset init'; without its 'reset' option the target stays halted
        if not path.endswith(".bin"):
            raise ToolError(f"fake openocd reads only raw .bin images, not {path}")
        data = _read_image(path)
        _check_address(addresses[0] if addresses else None)
        if "preverify" in options and _matches(data, self.probe):
            self.log("** Contents match: skipping programming **")
        else:
            self.probe("flash", data=base64.b64encode(data).decode())
            self.log("** Programming Finished **")
            if "verify" in options:
                if not _matches(data, self.probe):
                    raise ToolError("** Verify Failed **")
                self.log("** Verified OK **")
        if "reset" in options:
            self.probe("reset", kind="hard")
        if "exit" in options:
            raise Shutdown

    def _verify_image(self, words: list[str]) -> None:
        self._need_init()
        if not words:
            raise ToolError("verify_image: missing file")
        data = _read_image(words[0])
        if words[0].endswith(".bin"):
            _check_address(int(words[1], 0) if len(words) > 1 and words[1] else None)
        if not _matches(data, self.probe):
            raise ToolError("checksum mismatch - attempting binary compare\ndiff 0 address 0x08000000")
        self.log(f"verified {len(data)} bytes")

    def _reset(self, words: list[str]) -> None:
        self._need_init()
        mode = words[0] if words else "run"
        kinds = {"run": "hard", "halt": "halt", "init": "halt"}
        if mode not in kinds:
            raise ToolError(f"reset: unknown mode '{mode}'")
        self.probe("reset", kind=kinds[mode])

    def _poll(self, words: list[str]) -> None:
        if words:  # poll on|off: background polling
            return
        self._need_init()
        self.probe("info")  # fails like OpenOCD's poll when the probe doesn't reach the target
        self.log("background polling: on")

    def _flash(self, words: list[str]) -> None:
        self._need_init()
        if words[:1] in (["erase_sector"], ["erase_address"]):
            self.probe("erase")
            self.log("erased sectors")
        else:
            raise ToolError(f"invalid subcommand 'flash {' '.join(words[:1])}'")


def _openocd(argv: list[str]) -> int:
    configs: list[str] = []
    commands: list[str] = []
    it = iter(argv)
    for arg in it:
        if arg in ("-f", "--file", "-c", "--command", "-s", "--search", "-d", "--debug"):
            value = next(it, None)
            if value is None and arg not in ("-d", "--debug"):
                raise ToolError(f"option {arg} needs an argument")
            if arg in ("-f", "--file"):
                configs.append(str(value))
            elif arg in ("-c", "--command"):
                commands.append(str(value))
        else:
            raise ToolError(f"unknown option {arg}")
    if not configs:
        raise ToolError("no config file given (-f interface/... -f target/...)")

    openocd = FakeOpenOcd(_probe, log=lambda text: print(text, file=sys.stderr))
    try:
        for line in commands:
            for words in tcl_words(line):
                openocd.run(words)
    except Shutdown:
        return 0
    print("fake openocd: no 'shutdown'; a real openocd would keep running as a server", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in TOOLS:
        print(f"usage: fake_tools {{{','.join(TOOLS)}}} ...", file=sys.stderr)
        return 2
    tool, args = argv[0], argv[1:]
    log = os.environ.get("DUMMY_FAKE_TOOL_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps({"tool": tool, "args": args}) + "\n")
    try:
        return _probe_rs(args) if tool == "probe-rs" else _openocd(args)
    except ToolError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:  # argparse
        return int(exc.code or 0) if not isinstance(exc.code, str) else 2


def install_fake_tools(directory: Path, probe_port: int, log: Path | None = None) -> Path:
    """Write ``probe-rs`` and ``openocd`` wrappers into ``directory``; return it."""
    directory.mkdir(parents=True, exist_ok=True)
    log = log or directory / "calls.jsonl"
    for tool in TOOLS:
        path = directory / tool
        path.write_text(
            "#!/bin/sh\n"
            f"export DUMMY_DEVICE_PROBE_PORT={probe_port}\n"
            f'export DUMMY_FAKE_TOOL_LOG="${{DUMMY_FAKE_TOOL_LOG:-{log}}}"\n'
            f'exec "{sys.executable}" -c "{_ENTRY}" {tool} "$@"\n'
        )
        path.chmod(0o755)
    return directory


if __name__ == "__main__":
    sys.exit(main())
