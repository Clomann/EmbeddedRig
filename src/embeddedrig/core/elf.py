"""Reading an ELF without a target: symbols, source lines from DWARF, and memory use.

Needs pyelftools (``pip install 'embeddedrig[elf]'``), pure Python, no binutils. Addresses are
virtual (run-time) addresses; on ARM a set bit 0 on a code address (Thumb) is ignored.
"""

from __future__ import annotations

import bisect
import io
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from embeddedrig.core.errors import InvalidArgument, NotSupported

_CACHE_SIZE = 4
_cache: OrderedDict[tuple[str, int, int], ElfImage] = OrderedDict()
_cache_lock = threading.Lock()

# Cortex-M's architectural address map (ARMv7-M/ARMv8-M): the Code region, where MCUs put
# their flash, and the SRAM region. Used when no board memory map is given.
_CORTEX_M_MAP = {"flash": (0x0000_0000, 0x2000_0000), "ram": (0x2000_0000, 0x2000_0000)}
_SIZE = re.compile(r"^\s*(0x[0-9a-f]+|\d+)\s*([kmg])?i?b?\s*$", re.IGNORECASE)
_RANK = {"STB_GLOBAL": 0, "STB_WEAK": 1, "STB_LOCAL": 2}


def _elftools() -> Any:
    try:
        from elftools.elf.elffile import ELFFile
    except ImportError as exc:
        raise NotSupported(
            "the ELF tools need pyelftools, which is not installed", hint="pip install 'embeddedrig[elf]'"
        ) from exc
    return ELFFile


def open_elf(path: Path) -> ElfImage:
    """The parsed ELF at ``path``; the last few are kept while their file doesn't change."""
    _elftools()
    st = path.stat()
    key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    image = ElfImage(path)
    with _cache_lock:
        _cache[key] = image
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return image


def parse_size(value: Any) -> int:
    """A size or address from a profile: an int, or text such as ``0x08000000``, ``192K``, ``2M``."""
    if isinstance(value, int):
        return value
    m = _SIZE.match(str(value))
    if not m:
        raise InvalidArgument(f"not a size: {value!r}")
    unit = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}.get((m.group(2) or "").lower(), 1)
    return int(m.group(1), 0) * unit


def memory_map(board_memory: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """``{region: (base, size)}`` from a board profile's ``memory`` block."""
    out = {}
    for name, region in board_memory.items():
        if isinstance(region, dict) and "base" in region and "size" in region:
            out[name] = (parse_size(region["base"]), parse_size(region["size"]))
    return out


def hexaddr(value: int) -> str:
    return f"0x{value:08x}"


def where(located: dict[str, Any] | None) -> str:
    """``symbol+0xoffset (file:line)`` for a ``symbolize`` result; empty without a symbol."""
    if not located or not located.get("symbol"):
        return ""
    out = f"{located['symbol']}+0x{located['offset']:x}"
    if located.get("file"):
        name = re.split(r"[\\/]", located["file"])[-1]
        place = f"{name}:{located['line']}" if located.get("line") else name
        inner = (located.get("frames") or [{}])[0]
        if inner.get("inlined") and inner.get("function"):
            place = f"{inner['function']} inlined, {place}"
        out += f" ({place})"
    return out


@dataclass(frozen=True)
class Symbol:
    name: str
    address: int
    size: int
    type: str  # function, object or label
    binding: str
    section: str
    file: str | None = None  # for a local symbol: the source file the symbol table names


@dataclass(frozen=True)
class Section:
    name: str
    kind: str  # code, rodata, data, bss or tls
    address: int
    load_address: int
    size: int
    stored: bool  # has content in the file (programmed into memory)
    berkeley: str  # how GNU size counts it: text, data or bss


class ElfImage:
    """One ELF file, read into memory, with its symbol table and lazily parsed DWARF."""

    def __init__(self, path: Path) -> None:
        ELFFile = _elftools()
        self.path = path
        self._lock = threading.RLock()
        self.dwarf_problem: str | None = None  # set when DWARF couldn't be read for an address
        try:
            self._elf = ELFFile(io.BytesIO(path.read_bytes()))
            self.machine = str(self._elf["e_machine"])
            self.is_arm = self.machine == "EM_ARM"
            self.entry = int(self._elf["e_entry"])
            self.segments = [s for s in self._elf.iter_segments() if s["p_type"] == "PT_LOAD"]
            self.sections = self._read_sections()
            self.symbols, self.labels = self._read_symbols()
            self._dwarf = _Dwarf(self._elf) if self._elf.has_dwarf_info() else None
        except Exception as exc:  # pyelftools raises many kinds on a file that isn't an ELF
            raise InvalidArgument(f"{path} can't be read as an ELF: {type(exc).__name__}: {exc}") from exc
        self.has_dwarf = self._dwarf is not None
        self._section_starts = [s.address for s in self.sections]
        self._sym_starts = [s.address for s in self.symbols]
        self._label_starts = [s.address for s in self.labels]
        self._max_size = max((s.size for s in self.symbols), default=0)

    # -- reading ------------------------------------------------------------------------
    def _read_sections(self) -> list[Section]:
        from elftools.elf.constants import SH_FLAGS

        out = []
        for sec in self._elf.iter_sections():
            flags, size = sec["sh_flags"], sec["sh_size"]
            if not flags & SH_FLAGS.SHF_ALLOC or size == 0:
                continue
            stored = sec["sh_type"] != "SHT_NOBITS"
            if flags & SH_FLAGS.SHF_TLS:
                kind = "tls"
            elif not stored:
                kind = "bss"
            elif flags & SH_FLAGS.SHF_EXECINSTR:
                kind = "code"
            else:
                kind = "data" if flags & SH_FLAGS.SHF_WRITE else "rodata"
            # GNU size (Berkeley): code or read-only is text, other content data, the rest bss
            if flags & SH_FLAGS.SHF_EXECINSTR or not flags & SH_FLAGS.SHF_WRITE:
                berkeley = "text"
            else:
                berkeley = "data" if stored else "bss"
            load = sec["sh_addr"]
            for seg in self.segments:
                if seg.section_in_segment(sec):
                    load = sec["sh_addr"] - seg["p_vaddr"] + seg["p_paddr"]
                    break
            out.append(Section(sec.name, kind, sec["sh_addr"], load, size, stored, berkeley))
        return sorted(out, key=lambda s: (s.address, s.name))

    def _read_symbols(self) -> tuple[list[Symbol], list[Symbol]]:
        """Sized functions and objects (one per address and size: the best-named alias), and
        labels without a size (assembly symbols), both sorted by address."""
        table = self._elf.get_section_by_name(".symtab")
        if table is None:
            return [], []
        names = {i: s.name for i, s in enumerate(self._elf.iter_sections())}
        best: dict[tuple[int, int], tuple[tuple[int, ...], Symbol]] = {}
        self._by_name: dict[str, list[Symbol]] = {}  # every name, aliases too, for lookup
        source = None  # the latest STT_FILE: local symbols after it come from that file
        for sym in table.iter_symbols():
            kind, bind = sym["st_info"]["type"], sym["st_info"]["bind"]
            name, shndx = sym.name, sym["st_shndx"]
            if kind == "STT_FILE":
                source = name or None
                continue
            if kind not in ("STT_FUNC", "STT_OBJECT", "STT_NOTYPE") or not name or not isinstance(shndx, int):
                continue
            if name.startswith("$") or shndx == 0:  # ARM mapping symbols ($t, $d), undefined
                continue
            address = sym["st_value"]
            if self.is_arm and kind == "STT_FUNC":
                address &= ~1
            size = sym["st_size"]
            typ = {"STT_FUNC": "function", "STT_OBJECT": "object"}.get(kind, "label")
            if typ == "label" and size:
                typ = "object"
            s = Symbol(name, address, size, typ, bind, names.get(shndx, ""), source if bind == "STB_LOCAL" else None)
            self._by_name.setdefault(name, []).append(s)
            rank = (typ == "label", _RANK.get(bind, 3), name.startswith("_"), len(name))
            key = (address, size)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, s)
        found = sorted((s for _, s in best.values()), key=lambda s: (s.address, -s.size))
        return [s for s in found if s.size], [s for s in found if not s.size]

    # -- lookups ------------------------------------------------------------------------
    def section_at(self, address: int) -> Section | None:
        i = bisect.bisect_right(self._section_starts, address) - 1
        while i >= 0:
            s = self.sections[i]
            if s.address <= address < s.address + s.size and s.kind != "tls":
                return s
            if s.address + s.size <= address and s.kind != "tls":
                return None
            i -= 1
        return None

    def symbol_at(self, address: int) -> tuple[Symbol, int] | None:
        """The function or object that holds ``address``, else the closest label before it in
        the same section, with the offset into it."""
        i = bisect.bisect_right(self._sym_starts, address) - 1
        while i >= 0 and self.symbols[i].address + self._max_size > address:
            s = self.symbols[i]
            if address < s.address + s.size:
                return s, address - s.address
            i -= 1
        section = self.section_at(address)
        i = bisect.bisect_right(self._label_starts, address) - 1
        if section is None or i < 0:
            return None
        label = self.labels[i]
        j = bisect.bisect_right(self._sym_starts, address) - 1
        before = self.symbols[j] if j >= 0 else None  # a function between label and address ends it
        if label.address < section.address or (before and label.address < before.address + before.size):
            return None
        return label, address - label.address

    def lookup(self, name: str) -> Symbol:
        """The symbol called ``name``; ``FILE:NAME`` picks a local (static) one by the source file
        the symbol table names, as GDB's ``break FILE:FUNCTION``. A name that several files
        define names the global one, if there is one. Raises ``InvalidArgument`` for a name it
        doesn't have, or can't pick one for."""
        file, sep, bare = name.rpartition(":")
        found = self._by_name.get(bare.strip() if sep else name.strip(), [])
        if sep:
            found = [s for s in found if s.file and _basename(s.file) == _basename(file.strip())]
        unique = list({s.address: s for s in found}.values())
        if len(unique) > 1:
            unique = [s for s in unique if s.binding != "STB_LOCAL"] or unique
        if not unique:
            raise InvalidArgument(f"{self.path.name} has no symbol '{name}'",
                                  hint="elf_size_report with a filter lists the symbols")
        if len(unique) > 1:
            raise InvalidArgument(
                f"{self.path.name}: '{name}' names {len(unique)} symbols",
                candidates=[f"{s.file + ':' if s.file else ''}{s.name} at {hexaddr(s.address)}" for s in unique],
                hint="name one as FILE:SYMBOL",
            )
        return unique[0]

    def code_address(self, address: int) -> int:
        """``address`` without the Thumb bit, if that makes it a code address."""
        if self.is_arm and address & 1:
            section = self.section_at(address & ~1)
            if section is not None and section.kind == "code":
                return address & ~1
        return address

    def symbolize(self, address: int) -> dict[str, Any]:
        """Function (or object) and offset, section, and the source location with the chain of
        inlined functions, innermost first (as ``addr2line -f -i`` prints them)."""
        with self._lock:
            address = self.code_address(address)
            section = self.section_at(address)
            hit = self.symbol_at(address)
            frames = []
            if self._dwarf and section and section.kind == "code":
                try:
                    frames = self._dwarf.frames(address)
                except Exception as exc:  # noqa: BLE001 - DWARF it can't read: the symbol table still works
                    self.dwarf_problem = f"DWARF unreadable at {hexaddr(address)}: {type(exc).__name__}: {exc}"
        symbol, offset = (hit[0].name, hit[1]) if hit else (None, None)
        if not frames and symbol and section and section.kind == "code":  # no DWARF for it
            frames = [{"function": symbol, "file": hit[0].file, "line": None, "inlined": False}]
        elif frames and frames[-1]["function"] is None:  # assembly: line info, no function DIE
            frames[-1]["function"] = symbol
        inner = frames[0] if frames else {}
        return {
            "address": hexaddr(address),
            "symbol": symbol,
            "offset": offset,
            "type": hit[0].type if hit else None,
            "section": section.name if section else None,
            "file": inner.get("file"),
            "line": inner.get("line"),
            "frames": frames,
        }

    # -- memory use ---------------------------------------------------------------------
    def size_report(
        self,
        regions: dict[str, tuple[int, int]] | None = None,
        top: int = 20,
        filter: str | None = None,
        memory: str | None = None,
    ) -> dict[str, Any]:
        """Sections and load segments per memory region, GNU size's text/data/bss, and the
        ``top`` largest functions and objects (``filter``: a regex on the name; ``memory``: only
        those in that region). ``regions``: ``{name: (base, size)}``, e.g. from the board;
        without it, Cortex-M's address map (Code region as flash, SRAM region as RAM)."""
        sized = regions is not None
        if regions is None:
            if not self.is_arm:
                raise NotSupported(
                    f"{self.path.name} is not an ARM ELF ({self.machine}): give a memory map",
                    hint="pass a target whose board profile has a memory block",
                )
            regions = _CORTEX_M_MAP
        try:
            pattern = re.compile(filter) if filter else None
        except re.error as exc:
            raise InvalidArgument(f"filter is not a valid regex: {exc}") from exc
        if memory is not None and memory not in regions:
            raise InvalidArgument(f"no memory region '{memory}'", available=sorted(regions))

        def region_of(address: int) -> str | None:
            for name, (base, size) in regions.items():
                if base <= address < base + size:
                    return name
            return None

        used = {name: 0 for name in regions}
        outside = 0
        for seg in self.segments:
            vaddr, paddr, filesz, memsz = seg["p_vaddr"], seg["p_paddr"], seg["p_filesz"], seg["p_memsz"]
            parts = []
            if filesz:
                parts.append((paddr, filesz))  # what is programmed
            if vaddr != paddr:
                parts.append((vaddr, memsz))  # copied (or zeroed) at start-up
            elif memsz > filesz:
                parts.append((vaddr + filesz, memsz - filesz))
            for address, size in parts:
                name = region_of(address)
                if name is None:
                    outside += size
                else:
                    used[name] += size

        section_regions: dict[str, list[str]] = {}
        sections = []
        for s in self.sections:
            places = [] if s.kind == "tls" and not s.stored else [region_of(s.address)]
            if s.stored and s.load_address != s.address:
                places.append(region_of(s.load_address))
            names = sorted({p for p in places if p})
            section_regions[s.name] = names
            sections.append({
                "name": s.name, "kind": s.kind, "address": hexaddr(s.address),
                "load_address": hexaddr(s.load_address), "size": s.size, "regions": names,
            })

        berkeley = {"text": 0, "data": 0, "bss": 0}
        for s in self.sections:
            berkeley[s.berkeley] += s.size

        matched = [
            s for s in self.symbols
            if (pattern is None or pattern.search(s.name))
            and (memory is None or memory in section_regions.get(s.section, []))
        ]
        matched.sort(key=lambda s: (-s.size, s.address))
        symbols = [
            {"name": s.name, "address": hexaddr(s.address), "size": s.size, "type": s.type,
             "section": s.section, "regions": section_regions.get(s.section, [])}
            for s in matched[: max(top, 0)]
        ]
        out_regions = {}
        for name, (base, size) in regions.items():
            entry: dict[str, Any] = {"used": used[name], "base": hexaddr(base)}
            if sized:
                entry["size"] = size
                entry["percent"] = round(100.0 * used[name] / size, 1) if size else None
            out_regions[name] = entry
        return {
            "regions": out_regions,
            "outside_regions": outside,
            "memory_map": "board" if sized else "cortex-m",
            **berkeley,
            "sections": sections,
            "symbols": symbols,
            "symbols_matched": len(matched),
            "symbols_matched_size": sum(s.size for s in matched),
        }


class _Dwarf:
    """Source lines and inlined functions for one address, parsing only the compile unit that
    holds it (found through ``.debug_aranges``, else the units' address ranges)."""

    _NESTING = ("DW_TAG_subprogram", "DW_TAG_inlined_subroutine", "DW_TAG_lexical_block")

    def __init__(self, elf: Any) -> None:
        self.info = elf.get_dwarf_info()
        self._aranges = self.info.get_aranges()
        self._unit_ranges: list[tuple[int, int, int]] | None = None
        self._lines: dict[int, tuple[list[int], list[tuple[int, int, str | None, int]]]] = {}
        self._programs: dict[int, Any] = {}

    def frames(self, address: int) -> list[dict[str, Any]]:
        cu = self._unit_at(address)
        if cu is None:
            return []
        location = self._line_at(cu, address)
        chain = self._scopes(cu, address)
        frames: list[dict[str, Any]] = []
        file, line = location if location else (None, None)
        for die in reversed(chain):
            inlined = die.tag == "DW_TAG_inlined_subroutine"
            frames.append({"function": _die_name(die), "file": file, "line": line, "inlined": inlined})
            if inlined:
                attrs = die.attributes
                file = self._file_name(cu, attrs["DW_AT_call_file"].value) if "DW_AT_call_file" in attrs else None
                line = attrs["DW_AT_call_line"].value if "DW_AT_call_line" in attrs else None
        if not frames and location:
            frames.append({"function": None, "file": file, "line": line, "inlined": False})
        return frames

    # -- compile units -------------------------------------------------------------------
    def _unit_at(self, address: int) -> Any:
        offset = self._aranges.cu_offset_at_addr(address) if self._aranges else None
        if offset is None:
            if self._unit_ranges is None:
                self._unit_ranges = sorted(
                    (lo, hi, cu.cu_offset)
                    for cu in self.info.iter_CUs()
                    for lo, hi in self._ranges(cu, cu.get_top_DIE())
                )
            for lo, hi, cu_offset in self._unit_ranges:
                if lo <= address < hi:
                    offset = cu_offset
                    break
        return self.info.get_CU_at(offset) if offset is not None else None

    def _ranges(self, cu: Any, die: Any) -> list[tuple[int, int]]:
        attrs = die.attributes
        if "DW_AT_low_pc" in attrs and "DW_AT_high_pc" in attrs:
            lo, hi = attrs["DW_AT_low_pc"].value, attrs["DW_AT_high_pc"]
            return [(lo, hi.value if hi.form.startswith("DW_FORM_addr") else lo + hi.value)]
        if "DW_AT_ranges" not in attrs:
            return []
        lists = self.info.range_lists()
        if lists is None:
            return []
        top = cu.get_top_DIE().attributes
        base = top["DW_AT_low_pc"].value if "DW_AT_low_pc" in top else 0
        out = []
        for entry in lists.get_range_list_at_offset(attrs["DW_AT_ranges"].value, cu=cu):
            if hasattr(entry, "base_address"):
                base = entry.base_address
            elif entry.is_absolute:
                out.append((entry.begin_offset, entry.end_offset))
            else:
                out.append((base + entry.begin_offset, base + entry.end_offset))
        return out

    def _scopes(self, cu: Any, address: int) -> list[Any]:
        """The function and the inlined functions that hold ``address``, outermost first."""

        def walk(parent: Any) -> list[Any]:
            for child in parent.iter_children():
                if child.tag == "DW_TAG_namespace":
                    found = walk(child)
                    if found:
                        return found
                elif child.tag in self._NESTING and any(lo <= address < hi for lo, hi in self._ranges(cu, child)):
                    return ([] if child.tag == "DW_TAG_lexical_block" else [child]) + walk(child)
            return []

        return walk(cu.get_top_DIE())

    # -- line table ----------------------------------------------------------------------
    def _line_at(self, cu: Any, address: int) -> tuple[str | None, int] | None:
        if cu.cu_offset not in self._lines:
            self._lines[cu.cu_offset] = self._line_table(cu)
        starts, rows = self._lines[cu.cu_offset]
        i = bisect.bisect_right(starts, address) - 1
        if i >= 0 and address < rows[i][1]:
            return rows[i][2], rows[i][3]
        return None

    def _line_table(self, cu: Any) -> tuple[list[int], list[tuple[int, int, str | None, int]]]:
        program = self._program(cu)
        rows: list[tuple[int, int, str | None, int]] = []
        if program is None:
            return [], []
        names: dict[int, str | None] = {}
        previous = None
        for entry in program.get_entries():
            state = entry.state
            if state is None:
                continue
            if previous is not None and state.address > previous.address:
                if previous.file not in names:
                    names[previous.file] = self._file_name(cu, previous.file)
                rows.append((previous.address, state.address, names[previous.file], previous.line))
            previous = None if state.end_sequence else state
        rows.sort()
        return [r[0] for r in rows], rows

    def _program(self, cu: Any) -> Any:
        if cu.cu_offset not in self._programs:
            self._programs[cu.cu_offset] = self.info.line_program_for_CU(cu)
        return self._programs[cu.cu_offset]

    def _file_name(self, cu: Any, index: int) -> str | None:
        program = self._program(cu)
        if program is None:
            return None
        v5 = program.header["version"] >= 5
        files, dirs = program["file_entry"], program["include_directory"]
        i = index if v5 else index - 1
        if not 0 <= i < len(files):
            return None
        entry = files[i]
        name = _text(entry.name)
        top = cu.get_top_DIE().attributes
        comp_dir = _text(top["DW_AT_comp_dir"].value) if "DW_AT_comp_dir" in top else ""
        d = entry.dir_index
        if v5:
            directory = _text(dirs[d]) if d < len(dirs) else ""
        else:
            directory = _text(dirs[d - 1]) if 0 < d <= len(dirs) else comp_dir
        return _join(comp_dir, _join(directory, name))


def _die_name(die: Any) -> str | None:
    seen = 0
    while die is not None and seen < 8:
        attrs = die.attributes
        if "DW_AT_name" in attrs:
            return _text(attrs["DW_AT_name"].value)
        nxt = next((a for a in ("DW_AT_abstract_origin", "DW_AT_specification") if a in attrs), None)
        die = die.get_DIE_from_attribute(nxt) if nxt else None
        seen += 1
    return None


def _text(value: Any) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else str(value)


def _join(directory: str, name: str) -> str:
    """``name`` under ``directory``, unless it is absolute (POSIX or Windows paths)."""
    if not directory or name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", name):
        return name
    sep = "\\" if "\\" in directory and "/" not in directory else "/"
    return directory.rstrip("/\\") + sep + name


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def parse_address(value: Any) -> int:
    """An address: an int, or hex text with or without ``0x``."""
    if isinstance(value, int) and not isinstance(value, bool):
        address = value
    else:
        text = str(value).strip().lower()
        text = text.removeprefix("0x")
        if not re.fullmatch(r"[0-9a-f]{1,16}", text):
            raise InvalidArgument(f"not an address: {value!r} (give hex, e.g. 0x08000f5c)")
        address = int(text, 16)
    if address < 0:
        raise InvalidArgument(f"not an address: {value!r}")
    return address
