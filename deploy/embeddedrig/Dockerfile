# syntax=docker/dockerfile:1
# The EmbeddedRig server for a bench (../compose.yml). Build context: this repo's root, with the
# submodule third_party/embedded-debugger-mcp checked out.
#
# Everything EmbeddedRig needs is in /opt/embeddedrig: the Python environment, the debugger and the
# profiles of the simulated bench. A board's own tools don't belong here: they have containers of
# their own (../tools). An image that should have EmbeddedRig in it takes it over in one line (it must
# be based on Ubuntu 24.04 too, with python3):
#
#   COPY --from=<this image> /opt/embeddedrig /opt/embeddedrig

# embedded-debugger-mcp, which EmbeddedRig starts for each debug session (decision 0006). Its
# sources are touched, so that the cached target/ only saves rebuilding the dependencies.
FROM rust:1.100.1-slim-bookworm AS debugger
WORKDIR /src
COPY third_party/embedded-debugger-mcp /src/
RUN --mount=type=cache,id=embedded-debugger-mcp-cargo,target=/usr/local/cargo/registry,sharing=locked \
    --mount=type=cache,id=embedded-debugger-mcp-target,target=/src/target,sharing=locked \
    set -eu; \
    if [ ! -f Cargo.toml ]; then \
        echo "third_party/embedded-debugger-mcp is empty: run git submodule update --init" >&2; exit 1; \
    fi; \
    find /src -path /src/target -prune -o -exec touch {} +; \
    cargo build --release --locked --bin embedded-debugger-mcp; \
    install -D target/release/embedded-debugger-mcp /out/embedded-debugger-mcp

FROM ubuntu:24.04 AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv \
    && rm -rf /var/lib/apt/lists/*
# Which optional drivers to install (pyproject.toml)
ARG EXTRAS=serial,http,saleae,labgrid,can,mcumgr,pytest,elf
COPY pyproject.toml README.md LICENSE /src/
COPY src /src/src
COPY profiles /src/profiles
RUN --mount=type=cache,id=embeddedrig-pip,target=/root/.cache/pip \
    python3 -m venv /opt/embeddedrig \
    && /opt/embeddedrig/bin/pip install "/src[${EXTRAS}]"
COPY --from=debugger /out/embedded-debugger-mcp /opt/embeddedrig/bin/
COPY third_party/embedded-debugger-mcp/LICENSE /opt/embeddedrig/share/licenses/embedded-debugger-mcp/
COPY profiles/benches/renode.yaml /opt/embeddedrig/profiles/benches/
COPY profiles/boards/renode-*.yaml /opt/embeddedrig/profiles/boards/
COPY profiles/targets/*-renode.yaml /opt/embeddedrig/profiles/targets/
COPY profiles/apis/dummy-device.yaml /opt/embeddedrig/profiles/apis/

# openssh-client: to run tools in other containers (decision 0013)
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates openssh-client python3 \
    && rm -rf /var/lib/apt/lists/*
# dialout: the serial ports. The server has no login, so its user gets no root.
RUN userdel --remove ubuntu \
    && useradd --uid 1000 --create-home --groups dialout embeddedrig \
    && install -d -o embeddedrig -g embeddedrig /var/lib/embeddedrig /workspace \
    && install -d -o embeddedrig -g embeddedrig -m 700 /run/tool-login \
    && install -d /etc/embeddedrig/profiles \
    && install -d -m 1777 /var/lib/bench-captures
COPY --from=build /opt/embeddedrig /opt/embeddedrig
ENV PATH="/opt/embeddedrig/bin:${PATH}" \
    LANG=C.UTF-8 \
    EMBEDDEDRIG_PROFILES=/etc/embeddedrig/profiles:/opt/embeddedrig/profiles \
    EMBEDDEDRIG_STATE_DIR=/var/lib/embeddedrig
WORKDIR /workspace
USER embeddedrig
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/8765"]
CMD ["embeddedrig", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8765"]
