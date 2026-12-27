# syntax=docker/dockerfile:1
# Tool containers: EmbeddedRig runs a board's command line tools in them (../README.md, "Tools").
#
# base: an SSH server for EmbeddedRig and nothing else; build your own on it:
#
#   FROM embeddedrig-tools
#   USER root
#   RUN apt-get update && apt-get install -y --no-install-recommends gcc-arm-none-eabi cmake
#   USER tools
FROM debian:trixie-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends bash openssh-server \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
# The user of the embeddedrig container has the same number, so both can write to the workspace and
# read the login. dialout: the serial ports.
RUN useradd --uid 1000 --create-home --groups dialout tools \
    && install -d -o tools -g tools -m 700 /run/tool-login \
    && install -d -o tools -g tools /workspace
COPY tool-host /usr/local/bin/
WORKDIR /workspace
USER tools
EXPOSE 22
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s --retries=3 \
    CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/22"]
CMD ["tool-host"]

# esp: Espressif's esptool, for the ESP8266 and ESP32 family over a serial port
FROM base AS esp
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/esptool \
    && /opt/esptool/bin/pip install --no-cache-dir esptool==5.1.0
ENV PATH="/opt/esptool/bin:${PATH}"
USER tools
