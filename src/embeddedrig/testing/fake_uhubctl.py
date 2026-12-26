"""A fake ``uhubctl`` executable: a managed USB hub without the hardware.

It takes uhubctl's command line (the options of its ``print_usage``; those the fake has no use
for are accepted and ignored) and prints what uhubctl prints, in the same format: a "Current
status for hub" block per hub, "Sent power on|off request" and a "New status for hub" block
after each switch, one "Port N: XXXX words [device]" line per port, with the port status bits
and words of uhubctl's ``print_port_status``. Like uhubctl it switches both halves of a USB3
hub unless ``-e`` is given, waits ``-d`` seconds between the off and the on of ``cycle``,
and fails with exit code 1 where uhubctl does: no hub at the location, several hubs for one
action, an unknown option, an argument that isn't an option.

The hubs and which ports are off live in a JSON state file (``$FAKE_UHUBCTL_STATE``); every
call is appended to ``$FAKE_UHUBCTL_LOG`` (JSON lines), when set. Install a wrapper with
``install_fake_uhubctl(dir)`` and put ``dir`` first on ``PATH``. POSIX only.
"""

from __future__ import annotations

import getopt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

VERSION = "v2.6.0-fake"
# A USB3 hub as uhubctl sees it: two virtual hubs, USB2 and USB3, one physical device. A
# probe is plugged into port 3 (it enumerates on the USB2 half).
DEFAULT_HUBS: list[dict[str, Any]] = [
    {"location": "1-1", "description": "2109:2817 VIA Labs, Inc. USB2.0 Hub, USB 2.10, 4 ports, ppps",
     "super_speed": False, "ports": 4, "companion": "2-1",
     "devices": {"3": "0483:374e STMicroelectronics STLINK-V3 001A00000000000000000001"}},
    {"location": "2-1", "description": "2109:0817 VIA Labs, Inc. USB3.0 Hub, USB 3.00, 4 ports, ppps",
     "super_speed": True, "ports": 4, "companion": "1-1", "devices": {}},
]
SHORT = "l:L:n:s:H:p:a:d:r:w:feNSRy:vh"
LONG = ["location=", "level=", "vendor=", "search=", "searchhub=", "ports=", "action=", "delay=",
        "repeat=", "wait=", "force", "exact", "nodesc", "nosysfs", "reset", "sysdev=", "version", "help"]
ACTIONS = {"off": 0, "0": 0, "on": 1, "1": 1, "cycle": 2, "2": 2, "toggle": 3, "3": 3, "flash": 4, "4": 4}
_ENTRY = "import sys; from embeddedrig.testing.fake_uhubctl import main; sys.exit(main())"


class UsageError(Exception):
    pass


def _ports(spec: str, nports: int = 32) -> set[int]:
    """uhubctl's ``-p``: ``2``, ``1,3``, ``1-4`` or ``all``."""
    if spec.lower() == "all":
        return set(range(1, nports + 1))
    out: set[int] = set()
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


def _status(hub: dict[str, Any], port: int, off: set[int]) -> tuple[int, str]:
    """Status bits and words of one port, as uhubctl's ``print_port_status`` prints them."""
    device = None if port in off else hub["devices"].get(str(port))
    if hub["super_speed"]:
        bits = 0x00A0 if port in off else (0x0203 if device else 0x02A0)  # Rx.Detect, or U0
        if not bits & 0x0200:
            words = " off"
        else:
            words = " power 5gbps" + (" U0" if bits & 0x01E0 == 0 else " Rx.Detect")
    else:
        bits = 0x0000 if port in off else (0x0503 if device else 0x0100)
        if bits == 0:
            words = " off"
        else:
            words = " power" + (" highspeed" if bits & 0x0400 else "")
    if bits & 0x0002:
        words += " enable"
    if bits & 0x0001:
        words += " connect"
        words += f" [{device}]"
    return bits, words


def _print_hub(header: str, hub: dict[str, Any], ports: set[int], off: set[int]) -> None:
    print(f"{header} for hub {hub['location']} [{hub['description']}]")
    for port in range(1, hub["ports"] + 1):
        if port in ports:
            bits, words = _status(hub, port, off)
            print(f"  Port {port}: {bits:04x}{words}")


def run(argv: list[str], state_path: Path) -> int:
    try:
        opts, rest = getopt.getopt(argv, SHORT, LONG)
    except getopt.GetoptError as exc:
        print(f"uhubctl: {exc}", file=sys.stderr)
        print("Run with -h to get usage info.", file=sys.stderr)
        return 1
    if rest:
        print("Invalid command line syntax!\nRun with -h to get usage info.", file=sys.stderr)
        return 1
    named = {LONG_TO_SHORT.get(k, k.lstrip("-")): v for k, v in opts}
    if "v" in named:
        print(VERSION)
        return 0
    if "h" in named:
        print("uhubctl: utility to control USB port power for smart hubs.\nUsage: uhubctl [options]")
        return 1
    action = ACTIONS.get(named.get("a", "").lower(), -1) if "a" in named else -1
    location = named.get("l", "")
    exact = "e" in named
    delay = float(named.get("d", 2))
    state = json.loads(state_path.read_text()) if state_path.exists() else {"hubs": DEFAULT_HUBS, "off": {}}
    hubs = {h["location"]: h for h in state["hubs"]}

    if location:
        chosen = [location] if location in hubs else []
        companion = hubs[location].get("companion") if chosen else None
        if companion in hubs and not exact:
            chosen.append(companion)
    else:
        chosen = list(hubs)
    if not chosen:
        at = f" at location {location}" if location else ""
        print(f"No compatible devices detected{at}!\nRun with -h to get usage info.", file=sys.stderr)
        return 1
    physical = {min(h, hubs[h].get("companion") or h) for h in chosen}
    if len(physical) > 1 and action >= 0:
        print("Error: changing port state for multiple hubs at once is not supported.\n"
              "Use -l to limit operation to one hub!", file=sys.stderr)
        return 1

    for k in (0, 1):  # uhubctl's loop: k=0 for power off, k=1 for power on
        if (k == 0 and action == 1) or (k == 1 and action in (0, -1, 3)):
            continue
        for name in chosen:
            hub = hubs[name]
            ports = _ports(named["p"], hub["ports"]) if "p" in named else set(range(1, hub["ports"] + 1))
            ports &= set(range(1, hub["ports"] + 1))
            off = set(state["off"].get(name, []))
            _print_hub("Current status", hub, ports, off)
            if action < 0:
                continue
            should_be_on = bool(k) if action != 4 else not k
            for port in sorted(ports):
                if action == 3:
                    should_be_on = port in off
                if should_be_on:
                    off.discard(port)
                else:
                    off.add(port)
            state["off"][name] = sorted(off)
            print(f"Sent power {'on' if should_be_on else 'off'} request")
            _print_hub("New status", hub, ports, off)
        if k == 0 and action in (2, 4):
            time.sleep(delay)
    new = state_path.with_name(f"{state_path.name}.{os.getpid()}")
    new.write_text(json.dumps(state))
    os.replace(new, state_path)  # in one step: another call or the test may be reading it
    return 0


LONG_TO_SHORT = {
    "--location": "l", "--level": "L", "--vendor": "n", "--search": "s", "--searchhub": "H", "--ports": "p",
    "--action": "a", "--delay": "d", "--repeat": "r", "--wait": "w", "--force": "f", "--exact": "e",
    "--nodesc": "N", "--nosysfs": "S", "--reset": "R", "--sysdev": "y", "--version": "v", "--help": "h",
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    log = os.environ.get("FAKE_UHUBCTL_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(argv) + "\n")
    return run(argv, Path(os.environ.get("FAKE_UHUBCTL_STATE", "uhubctl-state.json")))


def install_fake_uhubctl(directory: Path, hubs: list[dict[str, Any]] | None = None) -> Path:
    """Write a ``uhubctl`` wrapper and its state (``hubs``, all ports on) into ``directory``;
    calls go to ``calls.jsonl`` there. Return the directory."""
    directory.mkdir(parents=True, exist_ok=True)
    state = directory / "uhubctl-state.json"
    state.write_text(json.dumps({"hubs": hubs if hubs is not None else DEFAULT_HUBS, "off": {}}))
    path = directory / "uhubctl"
    path.write_text(
        "#!/bin/sh\n"
        f'export FAKE_UHUBCTL_STATE="${{FAKE_UHUBCTL_STATE:-{state}}}"\n'
        f'export FAKE_UHUBCTL_LOG="${{FAKE_UHUBCTL_LOG:-{directory / "calls.jsonl"}}}"\n'
        f'exec "{sys.executable}" -c "{_ENTRY}" "$@"\n'
    )
    path.chmod(0o755)
    return directory


if __name__ == "__main__":
    sys.exit(main())
