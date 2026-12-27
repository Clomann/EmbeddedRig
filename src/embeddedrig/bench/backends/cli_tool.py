"""Base for flash/reset backends that run a probe tool's command line once per operation.

Each operation is an argv template. Strings are formatted with the variables below; a nested
list is an optional group that is left out when one of its variables is unset::

    ["{exe}", "download", "--chip", "{chip}", ["--probe", "{selector}"], "{image}"]

A profile can replace any template with ``commands: { reset_hard: [...] }``, e.g. when a tool
version spells an option differently. Operations: ``flash``, ``erase``, ``verify`` (exit code
0 means the target holds the image; used by ``flash.ensure_image``), ``reset_hard``,
``reset_soft``, ``reset_halt``. Probe tools leave the cores halted after ``flash``, also when it
fails, so ``reset_hard`` follows it.

Variables: every parameter of the capability and of its bench resource, plus ``exe``,
``image`` (absolute path), ``image_tcl`` (path quoted for Tcl), ``binary_format``
(``bin``/``hex``/``elf``, from the suffix), ``base_address`` (only for ``bin``, from the
slot, the ``base_address`` parameter or the board's ``memory.flash.base``), ``chip`` (default: the
board's ``mcu.part``) and the backend's own (see ``image_vars``).
"""

from __future__ import annotations

import string
import subprocess
import time
from pathlib import Path
from typing import Any, ClassVar

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.flash import Flasher, FlashReport
from embeddedrig.bench.capabilities.reset import ResetKind, Resetter
from embeddedrig.bench.tool_host import tool_host
from embeddedrig.core.errors import (
    ConfigError,
    EmbeddedRigError,
    NotSupported,
    OperationTimeout,
    ToolFailed,
)
from embeddedrig.core.host import HostContext

Template = list[Any]


def binary_format(image: Path) -> str:
    suffix = image.suffix.lower()
    return {".bin": "bin", ".hex": "hex", ".ihex": "hex"}.get(suffix, "elf")


def render(template: Template, variables: dict[str, Any], op: str) -> list[str]:
    """Format ``template``; drop optional groups whose variables are unset."""
    out: list[str] = []
    for item in template:
        if isinstance(item, list):
            if all(variables.get(name) is not None for s in item for name in _fields(str(s))):
                out.extend(str(s).format_map(variables) for s in item)
            continue
        missing = [name for name in _fields(str(item)) if variables.get(name) is None]
        if missing:
            raise ConfigError(f"command '{op}' needs '{missing[0]}' (set it in the profile)", template=template)
        out.append(str(item).format_map(variables))
    return out


def _fields(s: str) -> list[str]:
    return [name for _, name, _, _ in string.Formatter().parse(s) if name]


class CliToolBackend(Backend, Flasher, Resetter):
    PROVIDES = frozenset({"flash", "reset"})
    RUNS_ON = True
    RESOURCE_TYPES = frozenset({"debug_probe"})
    EXE: ClassVar[str] = ""
    COMMANDS: ClassVar[dict[str, Template]] = {}
    REQUIRED: ClassVar[tuple[str, ...]] = ()  # variables every command needs

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.commands: dict[str, Template] = {**self.COMMANDS, **(config.get("commands") or {})}
        self.timeout = float(config.get("timeout", 120))
        self.host = tool_host(config)
        exe = str(config.get("exe") or self.EXE)
        self.exe = exe if self.host else ctx.which(exe) or exe
        self.variables = self._variables(config)

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        exe = str(config.get("exe") or cls.EXE)
        if host := tool_host(config):
            if reason := host.missing(exe):
                return reason
        elif ctx.which(exe) is None:
            return f"executable '{exe}' not found on PATH (or set 'exe' to its path)"
        variables = cls._variables(config)
        missing = [name for name in cls.REQUIRED if variables.get(name) is None]
        if missing:
            return f"missing parameter '{missing[0]}'"
        return None

    @classmethod
    def _variables(cls, config: dict[str, Any]) -> dict[str, Any]:
        board = config.get("board") or {}
        resource = {k: v for k, v in (config.get("resource") or {}).items() if k not in ("type", "backend")}
        params = {k: v for k, v in config.items() if k not in ("resource", "board", "commands", "tool_host")}
        variables: dict[str, Any] = {**resource, **params}
        variables.setdefault("chip", (board.get("mcu") or {}).get("part"))
        flash = (board.get("memory") or {}).get("flash") or {}
        variables.setdefault("base_address", flash.get("base"))
        return variables

    def image_vars(self, image: Path, base_address: int | None = None) -> dict[str, Any]:
        """Variables that depend on the image; subclasses add tool-specific spellings."""
        fmt = binary_format(image)
        base = self.variables.get("base_address") if base_address is None else base_address
        if fmt == "bin" and base is None:
            raise ConfigError(
                f"{image.name} is a raw binary: set 'base_address' or the board's memory.flash.base"
            )
        return {
            "image": str(image),
            "image_tcl": "{" + str(image) + "}",
            "binary_format": fmt,
            "base_address": _hex(base) if fmt == "bin" else None,
        }

    def run(self, op: str, **extra: Any) -> subprocess.CompletedProcess[str]:
        """Run operation ``op``; raise ``ToolFailed`` unless it exits with 0 (``check``)."""
        return self._run(op, check=True, **extra)

    def _run(self, op: str, *, check: bool, **extra: Any) -> subprocess.CompletedProcess[str]:
        if op not in self.commands:
            raise NotSupported(f"{self.EXE} backend has no '{op}' command", available=sorted(self.commands))
        argv = render(self.commands[op], {**self.variables, "exe": self.exe, **extra}, op)
        try:
            if self.host:
                proc = self.host.run(argv, timeout=self.timeout)
            else:
                proc = subprocess.run(
                    argv, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=self.timeout
                )
        except subprocess.TimeoutExpired as exc:
            raise OperationTimeout(f"{self.EXE} {op} timed out after {self.timeout:g} s", command=argv) from exc
        except OSError as exc:
            raise ToolFailed(f"cannot run {argv[0]}: {exc.strerror or exc}", command=argv) from exc
        if check and proc.returncode != 0:
            raise self.failure(op, proc)
        return proc

    def failure(self, op: str, proc: subprocess.CompletedProcess[str]) -> ToolFailed:
        """The error for a failed ``op``: its last line of output, the command and the tail."""
        tail = "\n".join(proc.stdout.strip().splitlines()[-15:])
        last = tail.splitlines()[-1] if tail else f"exit code {proc.returncode}"
        return ToolFailed(f"{self.EXE} {op} failed: {last}", command=proc.args, exit_code=proc.returncode, output=tail)

    # Flasher
    def flash(
        self, image: Path, *, erase: bool = False, verify: bool = True, base_address: int | None = None
    ) -> FlashReport:
        image = Path(image).resolve()
        start = time.monotonic()
        try:
            if erase:
                self.erase()
            self.run("flash", **self.image_vars(image, base_address), **self.verify_vars(verify))
        except (ToolFailed, OperationTimeout) as err:
            halted = self._let_run()
            state = f"the target may still be halted: {halted}" if halted else "the target was reset and runs"
            raise type(err)(f"{err} ({state})", **err.details, running=not halted) from err
        took = time.monotonic() - start
        halted = self._let_run()
        return FlashReport(image, image.stat().st_size, verify, took, running=not halted, detail=halted or "")

    def _let_run(self) -> str | None:
        """Reset the target so that it runs; why it doesn't, if that fails."""
        try:
            self.reset("hard")
        except EmbeddedRigError as exc:
            return str(exc)
        return None

    def verify_vars(self, verify: bool) -> dict[str, Any]:
        return {}

    def erase(self) -> None:
        self.run("erase")

    def matches(self, image: Path, *, base_address: int | None = None) -> bool | None:
        if "verify" not in self.commands:
            return None
        image = Path(image).resolve()
        return self._run("verify", check=False, **self.image_vars(image, base_address)).returncode == 0

    # Resetter
    def reset(self, kind: ResetKind = "hard") -> None:
        self.run(f"reset_{kind}")


def _hex(value: Any) -> str:
    return hex(value) if isinstance(value, int) else str(value)
