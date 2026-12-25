"""ELF tools that need no target (M6): elf_symbolize, elf_size_report and fault_decode through
the MCP tools, on the dummy firmware's published ELF (release v0.3.0, with DWARF).

Ground truth comes from outside the code under test: the ELF header's entry point (the reset
handler), facts about the pinned release taken from GNU binutils (nm, size, addr2line, readelf
-l), and, where binutils that read ARM ELF are on PATH, those tools run on the same file.
The ELF is downloaded once into pytest's cache and checked against the SHA-256 in the
release's SHA256SUMS; without a network (and no cached copy) the tests skip.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import struct
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest
from helpers import REPO_PROFILES

from embeddedrig.frontends.cli.main import main

RELEASE = "0.3.0"
RELEASE_URL = (
    "https://github.com/Clomann/EmbeddedMCP-Renode-Dummy-Firmware/releases/download/"
    f"v{RELEASE}/dummy-firmware-{RELEASE}.elf"
)
RELEASE_SHA256 = "737fa486454d23543076536624832ca18fd0f416c5a9b17de98a24eb6edd2423"  # SHA256SUMS
SRC = "/home/runner/work/EmbeddedMCP-Renode-Dummy-Firmware/EmbeddedMCP-Renode-Dummy-Firmware"

# A precise bus fault: dummy_set_mode (device.c:45) passes a pointer past the end of RAM to
# strcmp, whose first load faults; the BusFault is disabled, so it escalates to HardFault. The
# same fault twice: as Zephyr prints it, and as register lines from a plain fault handler.
ZEPHYR_DUMP = """\
*** Booting Zephyr OS build v4.3.0 ***
[00:00:12.345,000] <err> os: ***** HARD FAULT *****
[00:00:12.345,000] <err> os:   Fault escalation (see below)
[00:00:12.345,000] <err> os: ***** BUS FAULT *****
[00:00:12.345,000] <err> os:   Precise data bus error
[00:00:12.345,000] <err> os:   BFAR Address: 0x20030000
[00:00:12.345,000] <err> os: r0/a1:  0x20030000  r1/a2:  0x0803a4c4  r2/a3:  0x00000000
[00:00:12.345,000] <err> os: r3/a4:  0x00000000 r12/ip:  0x00000000 r14/lr:  0x08020b0f
[00:00:12.345,000] <err> os:  xpsr:  0x61000000
[00:00:12.345,000] <err> os: Faulting instruction address (r15/pc): 0x08020704
[00:00:12.345,000] <err> os: >>> ZEPHYR FATAL ERROR 25: Unknown error on CPU 0
[00:00:12.345,000] <err> os: Current thread: 0x20000f00 (main)
[00:00:12.346,000] <err> os: Halting system
"""
REGISTER_LINES = """\
HardFault_Handler
CFSR  = 0x00008200
HFSR  = 0x40000000
MMFAR = 0x20030000
BFAR  = 0x20030000
R0 = 0x20030000  R1 = 0x0803a4c4  R2 = 0x00000000  R3 = 0x00000000
R12 = 0x00000000  LR = 0x08020b0f  PC = 0x08020704  PSR = 0x61000000
"""


@pytest.fixture(scope="session")
def firmware_elf(request) -> Path:
    cache = getattr(request.config, "cache", None)
    directory = cache.mkdir("dummy-firmware") if cache else request.getfixturevalue("tmp_path_factory").mktemp("fw")
    path = Path(directory) / f"dummy-firmware-{RELEASE}.elf"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != RELEASE_SHA256:
        try:
            with urllib.request.urlopen(RELEASE_URL, timeout=60) as response:
                data = response.read()
        except OSError as exc:
            pytest.skip(f"the dummy firmware's release can't be downloaded: {exc}")
        assert hashlib.sha256(data).hexdigest() == RELEASE_SHA256, "the pinned release changed"
        path.write_bytes(data)
    return path


@pytest.fixture
def env():
    """No simulator: these tools read files only."""
    return {}


@pytest.fixture
def profiles(tmp_path, firmware_elf):
    """Two targets on the dummy firmware's board: one with a GDB server per core, the ELF on
    one of them, and one whose build declares the ELF as its ``elf`` artifact."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    (root / "targets" / "elf-dual.yaml").write_text(
        "target: elf-dual\nboard: renode-stm32f429\nbench: renode\ngdb:\n"
        f"  app: {{ resource: sim, port: 3333, elf: '{firmware_elf}' }}\n"
        "  net: { resource: sim, port: 3334 }\n"
    )
    (root / "targets" / "elf-built.yaml").write_text(
        "target: elf-built\nboard: renode-stm32f429\nbench: renode\ncapabilities:\n"
        f"  build: {{ driver: command, cmd: 'true', artifacts: {{ elf: '{firmware_elf}' }} }}\n"
    )
    return root


def _binutil(tool: str, elf: Path) -> str | None:
    """A binutils ``tool`` on PATH that reads this ARM ELF (arm-none-eabi first)."""
    for name in (f"arm-none-eabi-{tool}", tool):
        exe = shutil.which(name)
        args = [exe, "-e", str(elf), "0"] if tool == "addr2line" else [exe, str(elf)]
        if exe and subprocess.run(args, capture_output=True, check=False).returncode == 0:
            return exe
    return None


def _nm(nm: str, elf: Path) -> dict[tuple[int, int], tuple[str, set[str]]]:
    """Sized functions and objects by (address, size): their type and the alias names."""
    out = subprocess.run([nm, "-S", "-f", "sysv", str(elf)], capture_output=True, text=True, check=True).stdout
    symbols: dict[tuple[int, int], tuple[str, set[str]]] = {}
    for parts in ([p.strip() for p in line.split("|")] for line in out.splitlines()):
        if len(parts) < 7 or parts[3] not in ("FUNC", "OBJECT", "NOTYPE") or not parts[4] or parts[2] in "aAUN":
            continue
        kind = "function" if parts[3] == "FUNC" else "object"
        address = int(parts[1], 16) & ~1 if kind == "function" else int(parts[1], 16)
        symbols.setdefault((address, int(parts[4], 16)), (kind, set()))[1].add(parts[0])
    return symbols


def _frames(result: dict) -> list[tuple]:
    return [(f["function"], f["file"], f["line"], f["inlined"]) for f in result["frames"]]


def test_symbolize_names_functions_source_lines_and_inlined_calls(mcp, firmware_elf):
    entry = struct.unpack_from("<I", firmware_elf.read_bytes(), 0x18)[0]  # ELF32 e_entry
    addresses = [hex(entry), "0x08025000", "20001188", "0x0803962c", "0x0"]
    res = mcp("elf_symbolize", addresses=addresses, elf=str(firmware_elf))
    assert res["ok"], res
    reset, inlined, data, libc, nothing = res["data"]["addresses"]

    # the entry point is the reset handler (Thumb bit dropped), in assembly: lines, no function DIE
    assert entry & 1 and reset["address"] == f"0x{entry & ~1:08x}"
    assert (reset["symbol"], reset["offset"], reset["section"]) == ("z_arm_reset", 0, "text")
    assert _frames(reset) == [("z_arm_reset", f"{SRC}/zephyr/arch/arm/core/cortex_m/reset.S", 95, False)]

    # an inlined call, innermost first, as addr2line -f -i prints it
    assert (inlined["symbol"], inlined["offset"]) == ("ethernet_send", 0x18)
    assert _frames(inlined) == [
        ("net_pkt_family", f"{SRC}/zephyr/include/zephyr/net/net_pkt.h", 539, True),
        ("ethernet_send", f"{SRC}/zephyr/subsys/net/l2/ethernet/ethernet.c", 1008, False),
    ]
    assert "ethernet_send+0x18 (net_pkt_family inlined, net_pkt.h:539)" in res["summary"]

    # a data address: the object and the offset into it, no source line
    assert (data["symbol"], data["offset"], data["type"], data["section"]) == ("server_ctx", 16, "object", "bss")
    assert data["frames"] == [] and data["line"] is None

    # a static libc function without DWARF: the source file the symbol table names (as addr2line)
    assert _frames(libc) == [("__ultoa_invert", "vflprintf.c", None, False)]

    assert nothing["symbol"] is None and nothing["section"] is None
    assert res["warnings"] == [f"1 address(es) are in no symbol of {firmware_elf.name}"]
    assert mcp("elf_symbolize", addresses=["main"], elf=str(firmware_elf))["error"]["code"] == "invalid_argument"


def test_the_elf_comes_from_the_target_profile(mcp, firmware_elf):
    # the profile's gdb block, per core: the caller names the core
    res = mcp("elf_symbolize", target="elf-dual", core="app", addresses=["0x080224dc"])
    assert res["ok"] and res["data"]["elf"] == str(firmware_elf), res
    assert res["data"]["addresses"][0]["symbol"] == "z_arm_reset"
    which = mcp("elf_symbolize", target="elf-dual", addresses=["0x080224dc"])
    assert which["error"]["code"] == "invalid_argument" and which["error"]["details"]["available"] == ["app", "net"]
    assert "core 'net' names no ELF" in mcp("elf_symbolize", target="elf-dual", core="net", addresses=["0"])["summary"]

    # no ELF in the profile: the build's elf artifact (the last build's, else as declared)
    built = mcp("elf_symbolize", target="elf-built", addresses=["0x080224dc"])
    assert built["ok"] and built["data"]["addresses"][0]["symbol"] == "z_arm_reset"
    assert mcp("elf_symbolize", target="dummy-device", addresses=["0"])["error"]["code"] == "invalid_argument"


def test_symbols_lines_and_sizes_agree_with_binutils(mcp, firmware_elf):
    nm, size, addr2line = (_binutil(t, firmware_elf) for t in ("nm", "size", "addr2line"))
    if not nm and not size:
        pytest.skip("no binutils on PATH that read ARM ELF")
    symbols = _nm(nm, firmware_elf) if nm else {}

    if addr2line and symbols:  # every 5th function nm knows, in the middle, with the inlined frames
        functions = sorted(k for k, (kind, _) in symbols.items() if kind == "function" and k[1] >= 4)[::5]
        addresses = [f"0x{(address + size // 2) & ~1:08x}" for address, size in functions]
        res = mcp("elf_symbolize", addresses=addresses, elf=str(firmware_elf))
        out = subprocess.run([addr2line, "-f", "-i", "-a", "-e", str(firmware_elf)], input="\n".join(addresses),
                             capture_output=True, text=True, check=True).stdout
        reference: list[list[tuple]] = []
        lines = out.splitlines()
        while lines:
            head = lines.pop(0)
            if head.startswith("0x"):
                reference.append([])
                continue
            file, _, line = re.sub(r" \(discriminator \d+\)$", "", lines.pop(0)).rpartition(":")
            reference[-1].append((None if head == "??" else head, None if file == "??" else file,
                                  int(line) if line.isdigit() and line != "0" else None))
        mine = [[(f["function"], f["file"], f["line"]) for f in r["frames"]] for r in res["data"]["addresses"]]
        assert len(addresses) > 100 and mine == reference

    report = mcp("elf_size_report", elf=str(firmware_elf), top=40)["data"]
    if size:  # Berkeley format: text data bss dec hex filename
        line = subprocess.run([size, str(firmware_elf)], capture_output=True, text=True, check=True).stdout
        assert [int(x) for x in line.splitlines()[1].split()[:3]] == [report["text"], report["data"], report["bss"]]
    if symbols:  # the largest functions and objects, aliases (same address and size) once
        expected = sorted(symbols, key=lambda k: (-k[1], k[0]))[:40]
        assert [(int(s["address"], 16), s["size"]) for s in report["symbols"]] == expected
        assert all(s["name"] in symbols[(int(s["address"], 16), s["size"])][1] for s in report["symbols"])


def test_size_report_per_region_of_the_board(mcp, firmware_elf):
    plain = mcp("elf_size_report", elf=str(firmware_elf), top=3)
    d = plain["data"]
    assert (d["text"], d["data"], d["bss"]) == (116476, 3528, 60304)  # arm-none-eabi-size
    # no board: Cortex-M's address map, bytes from the load segments (readelf -l: the file sizes
    # are what is programmed; RAM holds the copied .data and the zeroed .bss/noinit)
    assert d["memory_map"] == "cortex-m"
    assert d["regions"] == {"flash": {"used": 0x1C6B4 + 0xDDC + 0x44, "base": "0x00000000"},
                            "ram": {"used": 0xDDC + 0xEB8C, "base": "0x20000000"}}
    assert [s["name"] for s in d["symbols"]] == ["eth0_dma_buf", "_k_mem_slab_buf_tcp_conns_slab", "http_parser_execute"]
    sections = {s["name"]: s for s in d["sections"]}
    assert sections["datas"]["regions"] == ["flash", "ram"] and sections["datas"]["load_address"] == "0x0803c6b4"
    assert sections["bss"]["regions"] == ["ram"] and sections["text"]["regions"] == ["flash"]
    assert plain["warnings"] and "Cortex-M's address map" in plain["warnings"][0]

    # with a target: the regions and their sizes from its board
    res = mcp("elf_size_report", target="elf-dual", core="app", memory="ram", filter="^net_buf_")
    assert res["ok"] and res["warnings"] == [], res
    r = res["data"]["regions"]
    assert (r["flash"]["used"], r["flash"]["size"], r["flash"]["percent"]) == (120020, 2 << 20, 5.7)
    assert (r["ram"]["used"], r["ram"]["size"], r["ram"]["percent"]) == (63848, 192 << 10, 32.5)
    symbols = res["data"]["symbols"]
    assert {s["name"] for s in symbols} >= {"net_buf_data_tx_bufs", "net_buf_data_rx_bufs"}
    assert all(s["name"].startswith("net_buf_") and "ram" in s["regions"] and s["type"] == "object" for s in symbols)
    assert res["summary"].startswith(f"{firmware_elf.name}: flash 120020 B (5.7 % of 2097152), ram 63848 B")

    bad_region = mcp("elf_size_report", target="elf-dual", core="app", memory="ccm")
    assert bad_region["error"]["details"]["available"] == ["flash", "ram"]
    assert mcp("elf_size_report", elf=str(firmware_elf), filter="(")["error"]["code"] == "invalid_argument"


def test_fault_decode_ab_zephyr_dump_and_register_lines(mcp, firmware_elf, tmp_path, monkeypatch, capsys):
    expected = ("BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC 0x08020704 in strcmp+0x0, "
                "called from dummy_set_mode+0x8 (device.c:45)")
    zephyr = mcp("fault_decode", text=ZEPHYR_DUMP, elf=str(firmware_elf))
    plain = mcp("fault_decode", text=REGISTER_LINES, target="elf-built")  # the ELF from the build
    for res, source in ((zephyr, "log text"), (plain, "register")):
        assert res["ok"] and res["warnings"] == [] and res["summary"] == expected, res
        d = res["data"]
        assert [(f["fault"], f["bit"], f["from"]) for f in d["faults"]] == [
            ("BusFault", "PRECISERR", source), ("HardFault", "FORCED", source)]
        assert d["pc"]["location"]["symbol"] == "strcmp" and d["pc"]["location"]["line"] is None  # libc
        caller = d["lr"]["caller"]
        assert (caller["symbol"], caller["file"], caller["line"]) == (
            "dummy_set_mode", f"{SRC}/dummy-firmware/app/src/device.c", 45)
        assert d["xpsr"] == {"exception": 0, "context": "thread mode", "thumb": True}
        assert {"register": "BFAR", "address": "0x20030000", "valid": True, "symbol": None, "offset": None} in d[
            "fault_addresses"]
    # the plain handler prints MMFAR too, which CFSR says is not valid here
    assert {"register": "MMFAR", "address": "0x20030000", "valid": False} in plain["data"]["fault_addresses"]
    assert zephyr["data"]["zephyr"] == {"fatal_error": 25, "reason": "Unknown error", "cpu": 0, "thread": "main",
                                        "thread_address": "0x20000f00"}

    # without an ELF: the same fault, without symbols
    bare = mcp("fault_decode", text=REGISTER_LINES)
    assert bare["summary"] == "BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC 0x08020704"
    assert bare["warnings"] == ["no ELF given, so PC and LR are not symbolized"]
    assert mcp("fault_decode", text="all good")["error"]["code"] == "invalid_argument"

    # the CLI takes the dump from a file and prints the same summary
    log = tmp_path / "fault.log"
    log.write_text(ZEPHYR_DUMP)
    monkeypatch.setenv("EMBEDDEDRIG_STATE_DIR", str(tmp_path / "cli-state"))
    assert main(["--profiles", str(REPO_PROFILES), "elf", "fault", str(log), "--elf", str(firmware_elf)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == expected


def test_elf_tools_say_what_to_install_without_pyelftools(mcp, firmware_elf, monkeypatch):
    monkeypatch.setitem(sys.modules, "elftools.elf.elffile", None)  # as if not installed
    res = mcp("elf_symbolize", addresses=["0x080224dc"], elf=str(firmware_elf))
    assert res["error"]["code"] == "not_supported" and res["error"]["details"]["hint"] == "pip install 'embeddedrig[elf]'"
    assert mcp("fault_decode", text=REGISTER_LINES)["ok"]  # decoding without symbols needs no ELF reader
