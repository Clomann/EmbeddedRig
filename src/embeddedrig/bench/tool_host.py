"""Run a command line tool on this host or, over SSH, on a tool host (decision 0013).

A tool host is another machine or container that has the tools a board needs, such as its flashing
tool or its compiler. It is a bench resource, and a capability names it with ``runs_on``::

    resources:
      esp-tools: { type: tool_host, ssh: tools@esp-tools, login: /run/tool-login }

``ssh`` is a destination as for ``ssh``: ``[user@]host``, or a name from your SSH configuration.
``port`` is optional. ``login`` names a folder with the private key ``id_ed25519`` and the
``known_hosts`` to use, as the containers in ``deploy/tools`` share it; without it SSH uses your own
keys and configuration, but never asks for a password.

Files keep their path: firmware images, the build's folder and serial ports must be at the same
path on both sides. The tool host needs an SSH server and bash.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from embeddedrig.core.errors import ConfigError, ResourceUnavailable

RESOURCE_TYPE = "tool_host"
CONNECT_TIMEOUT_S = 5
_STOP_TIMEOUT_S = 10  # for the command to end once it was told to

# Runs its arguments in a process group of its own. Our end of stdin stays open while we wait for the
# command; once it closes (time is up, or we or the connection are gone) the group is stopped, so
# that no tool keeps e.g. a serial port. The command's stderr joins stdout and bash's own messages
# about jobs go nowhere: what arrives on stderr is SSH's.
_REMOTE = """
exec 3<&0 2>/dev/null
set -m
"$@" </dev/null 3<&- 2>&1 & command=$!
{
    read -r _ <&3
    trap '' TERM
    kill -TERM -- -$command
    for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 0.3; kill -0 -- -$command || exit; done
    kill -KILL -- -$command
} >/dev/null & watcher=$!
disown $watcher
wait $command; code=$?
kill -TERM -- -$watcher
exit $code
"""


class ToolHost:
    """A ``tool_host`` bench resource."""

    def __init__(self, resource: Mapping[str, Any]) -> None:
        self.destination = str(resource.get("ssh") or "")
        if not self.destination or self.destination.startswith("-"):
            raise ConfigError("'runs_on' needs a tool_host resource with 'ssh': [user@]host")
        if "${" in self.destination:
            raise ConfigError(f"unset environment variable in {self.destination}")
        self.port = resource.get("port")
        self.login = resource.get("login")

    def __str__(self) -> str:
        return self.destination

    def run(
        self,
        command: list[str] | str,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Run the command (a string: by the tool host's shell) with stderr in stdout. ``env`` adds to
        the tool host's own environment. Raises ``subprocess.TimeoutExpired`` like ``subprocess.run``,
        after the command was stopped, and ``ResourceUnavailable`` if the host can't be reached."""
        argv = ["sh", "-c", command] if isinstance(command, str) else [str(a) for a in command]
        if env:
            argv = ["env", *(f"{k}={v}" for k, v in env.items()), *argv]
        if cwd is not None:
            argv = ["sh", "-c", 'cd -- "$0" && exec "$@"', str(cwd), *argv]
        remote = shlex.join(["bash", "-c", _REMOTE, "embeddedrig", *argv])
        stdin, ours = os.pipe()
        try:
            proc = subprocess.Popen(
                [*self._ssh(), "--", self.destination, remote],
                stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
            )
        except OSError as exc:
            os.close(ours)
            raise ResourceUnavailable(f"cannot run ssh: {exc.strerror or exc}", tool_host=str(self)) from exc
        finally:
            os.close(stdin)
        try:
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                os.close(ours)
                ours = -1
                try:
                    out, _ = proc.communicate(timeout=_STOP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    out = exc.stdout
                raise subprocess.TimeoutExpired(command, timeout, output=out) from None
        finally:
            if ours >= 0:
                os.close(ours)
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        if proc.returncode == 255 and err.strip():  # ssh's own exit code, with its message
            raise ResourceUnavailable(
                f"tool host {self} not reachable: {err.strip().splitlines()[-1]}", tool_host=str(self)
            )
        return subprocess.CompletedProcess(command, proc.returncode, out)

    def missing(self, *exes: str, cwd: Path | None = None) -> str | None:
        """Why the executables can't be run there, ``None`` if they can. ``cwd``: where a relative
        path such as ``./build.sh`` starts."""
        if shutil.which("ssh") is None:
            return "executable 'ssh' not found on PATH (it runs the tools on the tool host)"
        try:
            for exe in exes or ("sh",):
                folder = cwd if "/" in exe else None  # a build may still have to make its folder
                proc = self.run(["sh", "-c", 'command -v -- "$0"', exe], cwd=folder, timeout=2 * CONNECT_TIMEOUT_S)
                if proc.returncode != 0:
                    return f"executable '{exe}' not found on tool host {self}"
        except ResourceUnavailable as exc:
            return str(exc)
        except subprocess.TimeoutExpired:
            return f"tool host {self} doesn't answer"
        return None

    def _ssh(self) -> list[str]:
        options = {"BatchMode": "yes", "ConnectTimeout": CONNECT_TIMEOUT_S, "LogLevel": "ERROR",
                   "ServerAliveInterval": 5, "ServerAliveCountMax": 3}
        argv = ["ssh", "-T"]
        if self.login:
            login = Path(str(self.login)).expanduser()
            argv += ["-F", "none", "-i", str(login / "id_ed25519")]
            options |= {"IdentitiesOnly": "yes", "StrictHostKeyChecking": "yes",
                        "UserKnownHostsFile": login / "known_hosts"}
        if self.port:
            argv += ["-p", str(self.port)]
        return argv + [a for k, v in options.items() for a in ("-o", f"{k}={v}")]


def tool_host(config: Mapping[str, Any]) -> ToolHost | None:
    """The tool host an implementation's ``config`` names (``runs_on``), ``None`` for this host."""
    resource = config.get("tool_host")
    return ToolHost(resource) if resource else None


def check_tool_host(resource: Mapping[str, Any]) -> str | None:
    """Why the tool host can't be used now, ``None`` if it can (for the bench status)."""
    try:
        return ToolHost(resource).missing()
    except ConfigError as exc:
        return str(exc)
