#!/usr/bin/python3
"""Run either the headless Logic 2 automation server or, on demand, the Logic 2
desktop app with a browser viewer, never both: whichever runs owns the analyzer.

- server (default): logic_automation_server on port 10430, restarted if it exits.
- ui: Xvfb, openbox and the desktop app, x11vnc on localhost:5900, and noVNC
  (websockify) on port 6080. The automation port is closed meanwhile.

logic2-mode asks for a mode by writing REQUEST. The UI ends, and the server
returns, when its window is closed or when no viewer has been connected for the
idle time. A viewer is a VNC client of x11vnc; websockify opens one for each
browser that connects, while a bare probe of port 6080 does not count.
The supervisor writes its state to STATE for logic2-mode and the healthcheck.
A restart of the container (as after an analyzer is plugged in) starts in
server mode.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

RUN = Path("/tmp/logic2")
REQUEST = RUN / "request"
STATE = RUN / "state"
DEFAULT_IDLE_S = 15 * 60
DISPLAY = ":1"
SCREEN = "1600x900x24"
VNC_PORT = 5900
WEB_PORT = 6080
SERVER = ["/opt/logic2/server/logic_automation_server", "--host", "0.0.0.0", "--port", "10430"]


def log(message: str) -> None:
    print(f"logic2-supervisor: {message}", flush=True)


class Processes:
    """The processes of one mode, each in its own session so that stopping it
    also stops whatever it started (Electron starts several)."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.procs: list[subprocess.Popen[bytes]] = []
        if mode == "server":
            self._start(SERVER)
            return
        env = {**os.environ, "DISPLAY": DISPLAY}
        self._start(["Xvfb", DISPLAY, "-screen", "0", SCREEN, "-nolisten", "tcp"])
        socket = Path("/tmp/.X11-unix") / f"X{DISPLAY[1:]}"
        deadline = time.monotonic() + 10
        while not socket.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self._start(["openbox", "--config-file", "/etc/logic2/openbox.xml"], env)
        # Docker's 64 MB /dev/shm is too small for the renderer: it crashes as
        # soon as the main view opens unless it keeps shared memory in /tmp.
        self._start(["/opt/logic2-app/AppRun", "--no-sandbox", "--disable-gpu",
                     "--disable-dev-shm-usage"], env)
        self._start(["x11vnc", "-display", DISPLAY, "-rfbport", str(VNC_PORT), "-localhost",
                     "-forever", "-shared", "-nopw", "-quiet"])
        self._start(["websockify", "--web", "/usr/share/novnc", f"0.0.0.0:{WEB_PORT}",
                     f"localhost:{VNC_PORT}"])

    def _start(self, argv: list[str], env: dict[str, str] | None = None) -> None:
        self.procs.append(subprocess.Popen(argv, env=env, start_new_session=True))

    def alive(self) -> bool:
        return all(p.poll() is None for p in self.procs)

    def stop(self) -> None:
        for p in reversed(self.procs):
            _signal(p, signal.SIGTERM)
        deadline = time.monotonic() + 10
        for p in reversed(self.procs):
            try:
                p.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _signal(p, signal.SIGKILL)
                p.wait()


def _signal(p: subprocess.Popen[bytes], sig: int) -> None:
    try:
        os.killpg(p.pid, sig)
    except ProcessLookupError:
        pass


def viewers() -> int:
    """Established TCP connections to x11vnc."""
    count = 0
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if int(fields[1].rsplit(":", 1)[1], 16) == VNC_PORT and fields[3] == "01":
                count += 1
    return count


def take_request() -> dict | None:
    try:
        request = json.loads(REQUEST.read_text())
    except (OSError, ValueError):
        return None
    REQUEST.unlink(missing_ok=True)
    return request


def write_state(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def main() -> None:
    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    RUN.mkdir(exist_ok=True)
    REQUEST.unlink(missing_ok=True)

    current = Processes("server")
    since = last_viewer = time.time()
    idle_s = DEFAULT_IDLE_S
    log("server mode")

    def switch(mode: str, why: str) -> None:
        nonlocal current, since, last_viewer
        log(f"{mode} mode ({why})")
        current.stop()
        current = Processes(mode)
        since = last_viewer = time.time()

    while not stopping:
        request = take_request()
        if request and request.get("mode") in ("server", "ui"):
            if request["mode"] == "ui":
                idle_s = float(request.get("idle_s") or DEFAULT_IDLE_S)
            if request["mode"] != current.mode:
                switch(request["mode"], "requested")
            else:
                last_viewer = time.time()
        if not current.alive():
            if current.mode == "ui":
                switch("server", "the UI ended")
            else:
                log("the server exited; restarting it")
                time.sleep(2)
                switch("server", "restart")
        n = viewers() if current.mode == "ui" else 0
        now = time.time()
        if n:
            last_viewer = now
        if current.mode == "ui" and now - last_viewer > idle_s:
            switch("server", f"no viewer for {idle_s / 60:g} min")
            continue
        state = {"mode": current.mode, "since": since}
        if current.mode == "ui":
            state |= {"viewers": n, "idle_s": idle_s, "idle_for_s": round(now - last_viewer)}
        write_state(state)
        time.sleep(1)
    current.stop()


if __name__ == "__main__":
    main()
