# syntax=docker/dockerfile:1.7
# Saleae Logic 2 for the bench: the only process that opens the logic analyzer.
# By default the supervisor runs the headless automation server, which clients
# (EmbeddedRig, scripts) reach over the Compose network with the Logic 2
# automation API (gRPC, port 10430). On demand (logic2-mode ui) it swaps the
# server for the Logic 2 desktop app on a virtual display, shown in a browser
# through noVNC on port 6080, and swaps back once no viewer has been connected
# for a while. Only one of the two runs at a time, so the UI has the analyzer
# to itself while it is open.
FROM ubuntu:24.04

ARG LOGIC2_AUTOMATION_VERSION=2.4.51

# The virtual display, VNC server, noVNC and window manager for the UI, and
# the libraries the desktop app (Electron) needs.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    fonts-dejavu-core \
    libasound2t64 \
    libatk-bridge2.0-0t64 \
    libgbm1 \
    libgtk-3-0t64 \
    libnss3 \
    libudev1 \
    libxss1 \
    novnc \
    openbox \
    python3 \
    python3-venv \
    websockify \
    x11vnc \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

# The server ships in the logic2-automation wheel, next to its analyzers.
RUN python3 -m venv /opt/logic2 \
    && /opt/logic2/bin/pip install --no-cache-dir "logic2-automation==${LOGIC2_AUTOMATION_VERSION}" \
    && ln -s "$(/opt/logic2/bin/python -c 'import pathlib, saleae.automation as a; print(pathlib.Path(a.__file__).parent.parent / "automation_server")')" /opt/logic2/server \
    && /opt/logic2/server/logic_automation_server --version

# The desktop app of the same release, unpacked so it needs no FUSE.
RUN curl -fsSL -o /tmp/Logic.AppImage \
        "https://downloads2.saleae.com/logic2/Logic-${LOGIC2_AUTOMATION_VERSION}-linux-x64.AppImage" \
    && chmod +x /tmp/Logic.AppImage \
    && cd /opt && /tmp/Logic.AppImage --appimage-extract >/dev/null \
    && mv /opt/squashfs-root /opt/logic2-app \
    && chmod -R a+rX /opt/logic2-app \
    && rm /tmp/Logic.AppImage \
    # The app warns when it finds no Saleae udev rules. They take effect on
    # the host (../README.md); this copy only answers the app's check.
    && install -D -m 0644 /opt/logic2/server/99-SaleaeLogic.rules /etc/udev/rules.d/99-SaleaeLogic.rules

# Udev rules on the host make the analyzer writable, so no root is needed.
# Exports go to /var/lib/bench-captures, a volume embeddedrig mounts at the
# same path; 1777 lets either container user write there first. The UI keeps
# its settings in ~/.config, a volume (created here so it belongs to logic2).
RUN useradd --system --create-home --shell /usr/sbin/nologin logic2 \
    && install -d -m 1777 /var/lib/bench-captures \
    && install -d -o logic2 -g logic2 /home/logic2/.config
COPY healthcheck.py openbox.xml /etc/logic2/
COPY supervisor.py /usr/local/bin/logic2-supervisor
COPY logic2-mode /usr/local/bin/logic2-mode
USER logic2

EXPOSE 10430 6080
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["/opt/logic2/bin/python", "/etc/logic2/healthcheck.py"]
CMD ["/usr/local/bin/logic2-supervisor"]
