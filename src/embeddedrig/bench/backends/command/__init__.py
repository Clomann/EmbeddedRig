"""Generic shell-command backend: a build, a power switch with on and off commands, or GPIO lines
(see ``gpio``).

Build parameters (all optional except ``cmd``)::

    build:
      driver: command
      cmd: "cmake --build build"       # string: run by the shell; list: run directly
      cwd: path/to/project              # default: current directory
      env: { KEY: value }
      artifacts: { elf: build/app.elf, image_bin: build/app.bin }   # relative to cwd
      variants: { debug: { env: { BUILD_TYPE: Debug } } }
      timeout: 600

Power: an outlet that commands switch, such as a home-made relay board with a command line
tool. The commands come from the capability or, more often, from its bench resource::

    dut-power: { type: power_switch, backend: command,
                 on: "relayctl 2 on", off: "relayctl 2 off", state: "relayctl 2 get" }

``state`` is optional and says whether the outlet is on: by its last line of output (``on``
or ``off``, ``1`` or ``0``, ``true`` or ``false``), else by its exit code (0: on, 1: off).
Without it the backend can't tell. ``on`` and ``off`` must exit with 0. ``cwd`` and ``env``
apply as for a build; ``timeout`` defaults to 30 s per power command.

Executables are also looked up next to the running Python, so tools installed into the same
environment as embeddedrig are found even when it is not activated. One given as a relative
path, such as ``./build.sh``, is relative to ``cwd``.

With ``runs_on`` the commands run on a tool host (``bench/tool_host.py``), in the same ``cwd`` there.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.backends.command.gpio import GPIO_COMMANDS, CommandGpio
from embeddedrig.bench.capabilities.build import BuildReport, BuildSystem
from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.bench.tool_host import tool_host
from embeddedrig.core.errors import ConfigError, NotSupported, OperationTimeout, ToolFailed
from embeddedrig.core.host import HostContext

POWER_COMMANDS = ("on", "off", "state")
_ON_WORDS = frozenset({"on", "1", "true"})
_OFF_WORDS = frozenset({"off", "0", "false"})


def _search_path() -> str:
    return os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])


def _executable(cmd: Any) -> str | None:
    if isinstance(cmd, list) and cmd:
        return str(cmd[0])
    if isinstance(cmd, str) and cmd.strip():
        return shlex.split(cmd)[0]
    return None


def _cwd(config: dict[str, Any]) -> Path:
    return Path(str(config.get("cwd") or ".")).expanduser().resolve()


def _commands(config: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """These commands from the capability, else from its bench resource."""
    resource = config.get("resource") or {}
    return {k: config.get(k, resource.get(k)) for k in names}


def _is_gpio(config: dict[str, Any]) -> bool:
    return (config.get("resource") or {}).get("type") == "gpio"


class CommandBackend(Backend, BuildSystem, PowerSwitch):
    PROVIDES = frozenset({"build", "power", "gpio"})
    RUNS_ON = True
    SETTINGS = frozenset(
        {"cmd", "cwd", "env", "artifacts", "variants", "timeout", "on",
         "off", "state", "set", "release", "get"}
    )
    RESOURCE_SETTINGS = frozenset({"timeout", "on", "off", "state", "set", "release", "get"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.cmd = config.get("cmd")
        self.power_commands = _commands(config, POWER_COMMANDS)
        self.gpio = CommandGpio(_commands(config, GPIO_COMMANDS), self._gpio) if _is_gpio(config) else None
        if reason := self._missing_command(config):
            raise ConfigError(f"command backend {reason}")
        self.cwd = _cwd(config)
        self.host = tool_host(config)
        self.env = {str(k): str(v) for k, v in (config.get("env") or {}).items()}
        self.variants: dict[str, dict[str, Any]] = dict(config.get("variants") or {})
        self.timeout = float(config.get("timeout", 600))
        self.power_timeout = float(config.get("timeout", (config.get("resource") or {}).get("timeout", 30)))

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        if reason := cls._missing_command(config):
            return reason
        host = tool_host(config)
        names = GPIO_COMMANDS if _is_gpio(config) else POWER_COMMANDS
        for cmd in (config.get("cmd"), *_commands(config, names).values()):
            if cmd is None:
                continue
            exe = _executable(cmd)
            if exe is None:
                return f"empty command {cmd!r}"
            if host:
                if reason := host.missing(exe, cwd=_cwd(config)):
                    return reason
            elif "/" in exe:  # a path, which the command itself takes relative to its cwd
                path = _cwd(config) / exe
                if ctx.which(str(path)) is None:
                    return f"executable '{path}' not found"
            elif ctx.which(exe) is None and shutil.which(exe, path=_search_path()) is None:
                return f"executable '{exe}' not found on PATH"
        return None

    @staticmethod
    def _missing_command(config: dict[str, Any]) -> str | None:
        if _is_gpio(config):
            commands = _commands(config, GPIO_COMMANDS)
            return None if commands["set"] or commands["get"] else "needs a 'set' or a 'get' command for its lines"
        power = _commands(config, POWER_COMMANDS)
        if config.get("cmd") is None and (power["on"] is None or power["off"] is None):
            return "needs 'cmd' (a build) or 'on' and 'off' commands (a power switch)"
        return None

    def capability(self, kind: str) -> Any:
        if kind == "gpio" and self.gpio is not None:
            return self.gpio
        return super().capability(kind)

    def close(self) -> None:
        if self.gpio is not None:
            self.gpio.close()

    def _run(self, cmd: list[str] | str, env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
        if self.host:
            return self.host.run(cmd, cwd=self.cwd, env=env, timeout=timeout)
        return subprocess.run(
            cmd,
            check=False,
            shell=isinstance(cmd, str),
            cwd=self.cwd,
            env={**os.environ, "PATH": _search_path(), **env},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )

    # -- BuildSystem -------------------------------------------------------------------
    def artifacts(self) -> dict[str, Path]:
        return {str(k): self.cwd / str(v) for k, v in (self.config.get("artifacts") or {}).items()}

    def build(self, variant: str | None = None) -> BuildReport:
        if _executable(self.cmd) is None:
            raise ConfigError("command backend needs 'cmd' for a build")
        env = dict(self.env)
        if variant is not None:
            if variant not in self.variants:
                raise NotSupported(f"unknown build variant '{variant}'", available=sorted(self.variants))
            env.update({str(k): str(v) for k, v in (self.variants[variant].get("env") or {}).items()})
        self.cwd.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        try:
            proc = self._run(self.cmd, env, self.timeout)
            ok, log = proc.returncode == 0, proc.stdout
            if not ok:
                log += f"\n[exit code {proc.returncode}]"
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
            ok, log = False, out + f"\n[timed out after {self.timeout:g} s]"
        found = {k: p for k, p in self.artifacts().items() if p.exists()} if ok else {}
        return BuildReport(ok, found, log, time.monotonic() - start)

    # -- PowerSwitch -------------------------------------------------------------------
    def set(self, on: bool) -> None:
        self._power("on" if on else "off", ok=(0,))

    def state(self) -> bool | None:
        if self.power_commands["state"] is None:
            return None
        proc = self._power("state", ok=(0, 1))
        lines = proc.stdout.strip().splitlines()
        word = lines[-1].strip().lower() if lines else ""
        if word in _ON_WORDS or word in _OFF_WORDS:
            return word in _ON_WORDS
        return proc.returncode == 0

    def _power(self, name: str, ok: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        cmd = self.power_commands[name]
        if _executable(cmd) is None:
            raise ConfigError(f"command backend has no '{name}' command for the power switch")
        return self._checked("power", name, cmd, ok)

    # -- Gpio --------------------------------------------------------------------------
    def _gpio(self, name: str, cmd: list[str] | str) -> str:
        return self._checked("gpio", name, cmd, ok=(0,)).stdout

    def _checked(self, what: str, name: str, cmd: Any, ok: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        try:
            proc = self._run(cmd, self.env, self.power_timeout)
        except subprocess.TimeoutExpired as exc:
            raise OperationTimeout(f"{what} '{name}' command timed out after {self.power_timeout:g} s", command=cmd) from exc
        except OSError as exc:
            raise ToolFailed(f"cannot run the {what} '{name}' command: {exc.strerror or exc}", command=cmd) from exc
        if proc.returncode not in ok:
            tail = "\n".join(proc.stdout.strip().splitlines()[-15:])
            last = tail.splitlines()[-1] if tail else f"exit code {proc.returncode}"
            raise ToolFailed(
                f"{what} '{name}' command failed: {last}", command=cmd, exit_code=proc.returncode, output=tail
            )
        return proc
