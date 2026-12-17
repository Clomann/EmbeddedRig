"""Generic shell-command build backend.

Profile parameters (all optional except ``cmd``)::

    build:
      driver: command
      cmd: "cmake --build build"       # string: run by the shell; list: run directly
      cwd: path/to/project              # default: current directory
      env: { KEY: value }
      artifacts: { elf: build/app.elf, image_bin: build/app.bin }   # relative to cwd
      variants: { debug: { env: { BUILD_TYPE: Debug } } }
      timeout: 600

Executables are also looked up next to the running Python, so tools installed into the same
environment as embedmcp are found even when it is not activated.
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

from embedmcp.bench.backends.base import Backend
from embedmcp.bench.capabilities.build import BuildReport, BuildSystem
from embedmcp.core.errors import ConfigError, NotSupported
from embedmcp.core.host import HostContext


def _search_path() -> str:
    return os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])


def _executable(cmd: Any) -> str | None:
    if isinstance(cmd, list) and cmd:
        return str(cmd[0])
    if isinstance(cmd, str) and cmd.strip():
        return shlex.split(cmd)[0]
    return None


class CommandBackend(Backend, BuildSystem):
    PROVIDES = frozenset({"build"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.cmd = config.get("cmd")
        if _executable(self.cmd) is None:
            raise ConfigError("command backend needs 'cmd' (string or list)")
        self.cwd = Path(str(config.get("cwd") or ".")).expanduser().resolve()
        self.env = {str(k): str(v) for k, v in (config.get("env") or {}).items()}
        self.variants: dict[str, dict[str, Any]] = dict(config.get("variants") or {})
        self.timeout = float(config.get("timeout", 600))

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        exe = _executable(config.get("cmd"))
        if exe is None:
            return "no 'cmd' configured"
        if ctx.which(exe) is None and shutil.which(exe, path=_search_path()) is None:
            return f"executable '{exe}' not found on PATH"
        return None

    def artifacts(self) -> dict[str, Path]:
        return {str(k): self.cwd / str(v) for k, v in (self.config.get("artifacts") or {}).items()}

    def build(self, variant: str | None = None) -> BuildReport:
        env = {**os.environ, "PATH": _search_path(), **self.env}
        if variant is not None:
            if variant not in self.variants:
                raise NotSupported(f"unknown build variant '{variant}'", available=sorted(self.variants))
            env.update({str(k): str(v) for k, v in (self.variants[variant].get("env") or {}).items()})
        self.cwd.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        try:
            proc = subprocess.run(
                self.cmd,
                check=False,
                shell=isinstance(self.cmd, str),
                cwd=self.cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=self.timeout,
            )
            ok, log = proc.returncode == 0, proc.stdout
            if not ok:
                log += f"\n[exit code {proc.returncode}]"
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
            ok, log = False, out + f"\n[timed out after {self.timeout:g} s]"
        found = {k: p for k, p in self.artifacts().items() if p.exists()} if ok else {}
        return BuildReport(ok, found, log, time.monotonic() - start)
