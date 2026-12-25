"""Decoding a Cortex-M fault from a log: ARMv7-M and ARMv8-M Mainline (Cortex-M3, M4, M7,
M33, M55, ...). ARMv6-M and ARMv8-M Baseline (M0, M0+, M23) have no fault status registers:
their dumps decode to the registers and the symbolized PC and LR only.

The text may be Zephyr's fault dump (``***** BUS FAULT *****``, ``r0/a1: 0x...``,
``Faulting instruction address (r15/pc): 0x...``; with ``CONFIG_EXTRA_EXCEPTION_INFO`` also
``CFSR: 0x...``), plain ``NAME: 0x...`` or ``NAME = 0x...`` lines as fault handlers print them,
or GDB's ``info registers``. Where a register appears twice with different values, the last
one counts and a warning says so; pass one dump at a time.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from embeddedrig.core.elf import where
from embeddedrig.core.errors import InvalidArgument

ARCH = "Cortex-M (ARMv7-M, ARMv8-M Mainline)"

_CORE = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc", "xpsr", "msp", "psp", "exc_return"]
_STATUS = ["cfsr", "hfsr", "mmfar", "bfar", "mmfsr", "bfsr", "ufsr", "sfsr", "sfar", "dfsr", "afsr"]
_CANONICAL = {"r13": "sp", "r14": "lr", "r15": "pc", "psr": "xpsr"}
_NAMES = r"r1[0-5]|r[0-9]|sp|lr|pc|xpsr|psr|msp|psp|exc_return|" + "|".join(_STATUS)
_ALIASES = r"a[1-4]|v[1-8]|ip|sp|lr|pc|fp|sb|sl"
# NAME[/ALIAS][)][ Address] (: | = | spaces) VALUE, VALUE as 0x-hex or 8 hex digits
_REGISTER = re.compile(
    rf"(?<![\w$])(?:stacked[ _]?)?(?P<name>{_NAMES})(?:/(?:{_ALIASES}))?\)?(?:\s+address)?"
    r"(?:\s*[:=]\s*|\s+)(?P<value>0x[0-9a-f]{1,8}|[0-9a-f]{8})\b",
    re.IGNORECASE,
)
_ZEPHYR_HEADER = re.compile(r"\*{5} (HARD FAULT|MPU FAULT|BUS FAULT|USAGE FAULT|SECURE FAULT) \*{5}")
_ZEPHYR_FATAL = re.compile(r">>> ZEPHYR FATAL ERROR (\d+): (.*?) on CPU (\d+)")
_ZEPHYR_THREAD = re.compile(r"Current thread: (0x[0-9a-f]+|\(nil\)) \((.*)\)", re.IGNORECASE)
_ZEPHYR_SFAR = re.compile(r"^\s*Address: (0x[0-9a-f]+)", re.IGNORECASE)
_EXCEPTION = re.compile(r"Fault! EXC #(\d+)")
_LOG_PREFIX = re.compile(r"^.*?<(?:err|wrn|inf|dbg)> [\w.]+: ")


@dataclass(frozen=True)
class _Bit:
    register: str
    bit: int
    name: str
    fault: str
    meaning: str
    zephyr: str | None = None  # how Zephyr's fault dump says it (under its fault's header)
    hint: str | None = None


_BITS = [
    _Bit("cfsr", 0, "IACCVIOL", "MemManage", "instruction fetch from a location the MPU forbids "
         "(or one that is never executable)", "Instruction Access Violation",
         "the PC itself is the bad address: see LR for where the jump came from"),
    _Bit("cfsr", 1, "DACCVIOL", "MemManage", "data access to a location the MPU forbids",
         "Data Access Violation"),
    _Bit("cfsr", 3, "MUNSTKERR", "MemManage", "MPU fault while unstacking on exception return",
         "Unstacking error", "the stacked frame is corrupt"),
    _Bit("cfsr", 4, "MSTKERR", "MemManage", "MPU fault while stacking on exception entry",
         "Stacking error (context area might be not valid)",
         "often a stack overflow into a guard region; the stacked registers may be garbage"),
    _Bit("cfsr", 5, "MLSPERR", "MemManage", "MPU fault during lazy floating-point state preservation",
         "Floating-point lazy state preservation error"),
    _Bit("cfsr", 8, "IBUSERR", "BusFault", "bus error on an instruction fetch", "Instruction bus error",
         "the PC itself is the bad address: see LR for where the jump came from"),
    _Bit("cfsr", 9, "PRECISERR", "BusFault", "precise data bus error: the stacked PC is the faulting "
         "instruction", "Precise data bus error"),
    _Bit("cfsr", 10, "IMPRECISERR", "BusFault", "imprecise data bus error, from a buffered write",
         "Imprecise data bus error",
         "the stacked PC is past the faulting store and BFAR is not valid: look at the writes "
         "just before the PC"),
    _Bit("cfsr", 11, "UNSTKERR", "BusFault", "bus fault while unstacking on exception return",
         "Unstacking error", "the stacked frame is corrupt"),
    _Bit("cfsr", 12, "STKERR", "BusFault", "bus fault while stacking on exception entry",
         "Stacking error", "often a stack pointer outside RAM (overflow); the stacked registers may be garbage"),
    _Bit("cfsr", 13, "LSPERR", "BusFault", "bus fault during lazy floating-point state preservation",
         "Floating-point lazy state preservation error"),
    _Bit("cfsr", 16, "UNDEFINSTR", "UsageFault", "undefined instruction",
         "Attempt to execute undefined instruction",
         "often a jump into data or erased flash, or code built for another core"),
    _Bit("cfsr", 17, "INVSTATE", "UsageFault", "invalid execution state: an instruction with the "
         "Thumb bit clear", "Illegal use of the EPSR",
         "usually a call through a function pointer with bit 0 clear, or a corrupted return address"),
    _Bit("cfsr", 18, "INVPC", "UsageFault", "invalid EXC_RETURN value loaded into the PC",
         "Illegal load of EXC_RETURN into PC"),
    _Bit("cfsr", 19, "NOCP", "UsageFault", "coprocessor instruction (e.g. FPU) while the coprocessor "
         "is disabled or absent", "No coprocessor instructions",
         "enable the FPU (CPACR) before using floating point, or build without FPU instructions"),
    _Bit("cfsr", 20, "STKOF", "UsageFault", "stack overflow caught by a stack limit register "
         "(ARMv8-M)", "Stack overflow (context area not valid)"),
    _Bit("cfsr", 24, "UNALIGNED", "UsageFault", "unaligned memory access", "Unaligned memory access",
         "trapped when CCR.UNALIGN_TRP is set, and always for LDM, STM, LDRD and STRD"),
    _Bit("cfsr", 25, "DIVBYZERO", "UsageFault", "integer division by zero (with CCR.DIV_0_TRP set)",
         "Division by zero"),
    _Bit("hfsr", 1, "VECTTBL", "HardFault", "bus fault while reading the vector table",
         "Bus fault on vector table read", "check VTOR and the vector table's location"),
    _Bit("hfsr", 30, "FORCED", "HardFault", "a configurable fault escalated to HardFault (its "
         "handler is disabled, or it happened in a handler of the same or higher priority)",
         "Fault escalation (see below)"),
    _Bit("hfsr", 31, "DEBUGEVT", "HardFault", "debug event while halting debug is off (e.g. a BKPT "
         "instruction without a debugger)", "Debug event"),
    _Bit("sfsr", 0, "INVEP", "SecureFault", "non-secure code called a secure address that is not a "
         "valid entry point", "Invalid entry point"),
    _Bit("sfsr", 1, "INVIS", "SecureFault", "invalid integrity signature in the exception frame",
         "Invalid integrity signature"),
    _Bit("sfsr", 2, "INVER", "SecureFault", "invalid exception return", "Invalid exception return"),
    _Bit("sfsr", 3, "AUVIOL", "SecureFault", "non-secure access to a secure address (attribution unit "
         "violation)", "Attribution unit violation"),
    _Bit("sfsr", 4, "INVTRAN", "SecureFault", "branch from secure to non-secure memory without the "
         "proper instruction", "Invalid transition"),
    _Bit("sfsr", 5, "LSPERR", "SecureFault", "SAU or IDAU violation during lazy floating-point state "
         "preservation", "Lazy state preservation"),
    _Bit("sfsr", 7, "LSERR", "SecureFault", "error in lazy floating-point state activation or "
         "deactivation", "Lazy state error"),
    _Bit("dfsr", 0, "HALTED", "Debug", "halt request or step"),
    _Bit("dfsr", 1, "BKPT", "Debug", "breakpoint (BKPT instruction or FPB match)"),
    _Bit("dfsr", 2, "DWTTRAP", "Debug", "DWT watchpoint or trace event"),
    _Bit("dfsr", 3, "VCATCH", "Debug", "vector catch"),
    _Bit("dfsr", 4, "EXTERNAL", "Debug", "external debug request (EDBGRQ)"),
]
# address-valid bits: which register holds the faulting address
_VALID = {"mmfar": ("cfsr", 7, "MMARVALID"), "bfar": ("cfsr", 15, "BFARVALID"), "sfar": ("sfsr", 6, "SFARVALID")}
_ZEPHYR_FAULTS = {"HARD FAULT": "HardFault", "MPU FAULT": "MemManage", "BUS FAULT": "BusFault",
                  "USAGE FAULT": "UsageFault", "SECURE FAULT": "SecureFault"}
_EXCEPTIONS = {1: "Reset", 2: "NMI", 3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault",
               7: "SecureFault", 11: "SVCall", 12: "DebugMonitor", 14: "PendSV", 15: "SysTick"}


def _hex(value: int) -> str:
    return f"0x{value:08x}"


def parse(text: str) -> tuple[dict[str, int], dict[str, set[int]], dict[str, Any], list[str]]:
    """Registers (by canonical lower-case name), the status bits Zephyr's messages imply (when
    it doesn't print the registers themselves), what Zephyr says about the error, and warnings."""
    registers: dict[str, int] = {}
    conflicts: set[str] = set()
    implied: dict[str, set[int]] = {}
    zephyr: dict[str, Any] = {}
    section: str | None = None
    for raw in text.splitlines():
        line = _LOG_PREFIX.sub("", raw)
        for m in _REGISTER.finditer(line):
            name = m.group("name").lower()
            name = _CANONICAL.get(name, name)
            value = int(m.group("value"), 16)
            if name in registers and registers[name] != value:
                conflicts.add(name)
            registers[name] = value
            if section and "address" in m.group(0).lower() and name in _VALID:  # "BFAR Address: ..."
                reg, bit, _ = _VALID[name]
                implied.setdefault(reg, set()).add(bit)
        if m := _ZEPHYR_HEADER.search(line):
            section = _ZEPHYR_FAULTS[m.group(1)]
            continue
        if m := _ZEPHYR_FATAL.search(line):
            zephyr.update(fatal_error=int(m.group(1)), reason=m.group(2), cpu=int(m.group(3)))
        if m := _ZEPHYR_THREAD.search(line):
            zephyr.update(thread=m.group(2), thread_address=m.group(1))
        if m := _EXCEPTION.search(line):
            zephyr["exception"] = _xpsr(int(m.group(1)))["context"]
        if section == "SecureFault" and (m := _ZEPHYR_SFAR.match(line)):
            registers["sfar"] = int(m.group(1), 16)
            implied.setdefault("sfsr", set()).add(6)
        if section:
            text_only = line.strip()
            for b in _BITS:
                if b.fault == section and b.zephyr and text_only.startswith(b.zephyr):
                    implied.setdefault(b.register, set()).add(b.bit)
    warnings = [f"{n.upper()} has several values in the text; the last one counts (pass one dump)"
                for n in sorted(conflicts)]
    return registers, implied, zephyr, warnings


def _status(registers: dict[str, int]) -> dict[str, int]:
    """CFSR from its parts (MMFSR, BFSR, UFSR) when the text has only those."""
    out = {k: registers[k] for k in ("cfsr", "hfsr", "sfsr", "dfsr") if k in registers}
    if "cfsr" not in out and any(k in registers for k in ("mmfsr", "bfsr", "ufsr")):
        mm, bf, uf = registers.get("mmfsr", 0), registers.get("bfsr", 0), registers.get("ufsr", 0)
        # each part on its own (Zephyr prints them shifted down), or already in CFSR's position
        out["cfsr"] = (mm & 0xFF) | (bf & 0xFF00 if bf > 0xFF else bf << 8) | (
            uf & 0xFFFF0000 if uf > 0xFFFF else uf << 16)
    return out


def decode(text: str, symbolize: Callable[[int], dict[str, Any]] | None = None) -> tuple[str, dict[str, Any], list[str]]:
    """Summary, decoded fault and warnings. ``symbolize``: address -> location (from an ELF)."""
    registers, implied, zephyr, warnings = parse(text)
    status = _status(registers)
    if not registers and not implied:
        raise InvalidArgument(
            "no Cortex-M fault registers found in the text",
            hint="pass the fault dump: e.g. Zephyr's, or lines such as 'CFSR: 0x00000400' and 'PC: 0x08001234'",
        )
    bits: dict[str, set[int]] = {}
    sources: dict[str, str] = {}
    for reg in ("cfsr", "hfsr", "sfsr", "dfsr"):
        if reg in status:
            bits[reg] = {i for i in range(32) if status[reg] >> i & 1}
            sources[reg] = "register"
        elif reg in implied:
            bits[reg] = implied[reg]
            sources[reg] = "log text"
    faults = []
    hints = []
    for b in _BITS:
        if b.bit in bits.get(b.register, set()):
            faults.append({"fault": b.fault, "bit": b.name, "meaning": b.meaning, "from": sources[b.register]})
            if b.hint:
                hints.append(f"{b.name}: {b.hint}")
    known = {(b.register, b.bit) for b in _BITS} | {(r, i) for r, i, _ in _VALID.values()}
    for reg, set_bits in bits.items():
        for i in sorted(set_bits):
            if (reg, i) not in known and sources[reg] == "register":
                warnings.append(f"{reg.upper()} bit {i} is set but has no meaning on {ARCH}")

    addresses = []
    for reg, (status_reg, bit, valid_name) in _VALID.items():
        if reg not in registers:
            continue
        valid = bit in bits[status_reg] if status_reg in bits else None
        entry: dict[str, Any] = {"register": reg.upper(), "address": _hex(registers[reg]), "valid": valid}
        if valid is None:
            entry["note"] = f"{status_reg.upper()} not in the text: {valid_name} unknown"
        if symbolize is not None and valid is not False:
            located = symbolize(registers[reg])
            entry["symbol"] = located.get("symbol")
            entry["offset"] = located.get("offset")
        addresses.append(entry)

    data: dict[str, Any] = {
        "arch": ARCH,
        "registers": {k: _hex(registers[k]) for k in _CORE + _STATUS if k in registers},
        "faults": faults,
        "fault_addresses": addresses,
        "hints": hints,
    }
    if "xpsr" in registers:
        data["xpsr"] = _xpsr(registers["xpsr"])
    if "exc_return" in registers:
        data["exc_return"] = _exc_return(registers["exc_return"])
    if zephyr:
        data["zephyr"] = zephyr
    if "pc" in registers:
        data["pc"] = {"value": _hex(registers["pc"])}
        if symbolize is not None:
            data["pc"]["location"] = located = symbolize(registers["pc"])
            if located.get("section") is None or not located.get("frames"):
                hints.append("the PC is not in the ELF's code: a jump to a bad address (see LR), or an ELF "
                             "that doesn't match the firmware")
    if "lr" in registers:
        lr = registers["lr"]
        data["lr"] = {"value": _hex(lr)}
        if lr >> 24 == 0xFF:
            data["lr"]["exc_return"] = _exc_return(lr)
        elif symbolize is not None:
            # the call before the return address: BL is 4 bytes, BLX 2, so 2 bytes back is in it
            data["lr"]["caller"] = symbolize((lr & ~1) - 2)
    if symbolize is None and ("pc" in registers or "lr" in registers):
        warnings.append("no ELF given, so PC and LR are not symbolized")
    return _summary(faults, addresses, data), data, warnings


def _xpsr(value: int) -> dict[str, Any]:
    number = value & 0x1FF
    name = _EXCEPTIONS.get(number) or (f"IRQ {number - 16}" if number >= 16 else f"exception {number}")
    return {
        "exception": number,
        "context": "thread mode" if number == 0 else f"handler mode ({name})",
        "thumb": bool(value >> 24 & 1),
    }


def _exc_return(value: int) -> dict[str, Any]:
    return {
        "value": _hex(value),
        "mode": "thread" if value & 0x8 else "handler",
        "stack": "PSP" if value & 0x4 else "MSP",
        "frame": "basic" if value & 0x10 else "extended (with FP registers)",
    }


def _summary(faults: list[dict[str, Any]], addresses: list[dict[str, Any]], data: dict[str, Any]) -> str:
    """E.g. ``BusFault (PRECISERR) at 0x20030000, escalated to HardFault; PC ... in f+0x4
    (f.c:12), called from g+0x8 (g.c:40)``."""
    causes = [f for f in faults if f["fault"] not in ("HardFault", "Debug")] or faults
    if causes:
        main = causes[0]["fault"]
        what = f"{main} ({', '.join(f['bit'] for f in causes if f['fault'] == main)})"
    else:
        what = "no fault status bit in the text"
    valid = [a for a in addresses if a["valid"]]
    if valid:
        a = valid[0]
        what += f" at {a['address']}" + (f" ({a['symbol']}+0x{a['offset']:x})" if a.get("symbol") else "")
    if causes and causes[0]["fault"] != "HardFault" and any(f["bit"] == "FORCED" for f in faults):
        what += ", escalated to HardFault"
    if "pc" in data:
        what += f"; PC {data['pc']['value']}"
        if at := where(data["pc"].get("location")):
            what += f" in {at}"
    if at := where(data.get("lr", {}).get("caller")):
        what += f", called from {at}"
    return what
