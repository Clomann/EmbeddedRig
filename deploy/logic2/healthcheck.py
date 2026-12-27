"""Healthy when whatever owns the analyzer answers: the automation server, or in
UI mode noVNC. For the server it prints the analyzers it sees, so
`docker inspect` shows whether one is connected; none is not a failure."""

import json
import socket
from pathlib import Path

try:
    mode = json.loads(Path("/tmp/logic2/state").read_text())["mode"]
except (OSError, ValueError, KeyError):
    mode = "server"

if mode == "ui":
    socket.create_connection(("127.0.0.1", 6080), timeout=5).close()
    print("Logic 2 UI open")
else:
    from saleae import automation

    with automation.Manager.connect(port=10430, connect_timeout_seconds=5) as manager:
        devices = manager.get_devices()
        print(", ".join(f"{d.device_type.name} {d.device_id}" for d in devices) or "no analyzer connected")
