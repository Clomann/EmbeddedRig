# syntax=docker/dockerfile:1.7
# Long-running OpenOCD: the only process that opens the debug probe. Clients
# (EmbeddedRig, Cortex-Debug in an IDE) connect over the Compose network.
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    openocd \
    && rm -rf /var/lib/apt/lists/*

# Udev rules on the host make the probe writable (../README.md), so no root is needed.
RUN useradd --system --no-create-home --shell /usr/sbin/nologin openocd
COPY bench.cfg healthcheck.sh /etc/openocd/embeddedrig/
USER openocd

EXPOSE 3333 4444 6666
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["bash", "/etc/openocd/embeddedrig/healthcheck.sh"]
CMD ["openocd", "-f", "/etc/openocd/embeddedrig/bench.cfg"]
