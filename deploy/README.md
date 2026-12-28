# Run a bench with Docker Compose

EmbeddedRig as a service that several people, agents and CI jobs share, with the programs that own
the bench's hardware next to it. EmbeddedRig doesn't need this: it also runs directly on the
machine the board is connected to (see the [main README](../README.md)).

| Service | What it does | In |
|---|---|---|
| `embeddedrig` | the MCP server on `http://127.0.0.1:8765/mcp`, with leases, journal and debugger | `compose.yml` |
| `renode` | simulated boards that run real firmware | `compose.yml` |
| `openocd` | owns the debug probe: flash, reset, GDB | `compose.hardware.yml` |
| `logic2` | owns the Saleae logic analyzer | `compose.hardware.yml`, with `--profile saleae` |
| `esp-tools` | `esptool` for ESP boards; an example for [other tools](#tools) | `compose.hardware.yml`, with `--profile esp` |

## Without hardware

On Linux with Docker Engine 25 and Compose 2.24 or newer:

```sh
git clone --recurse-submodules https://github.com/Clomann/EmbeddedRig.git
cd EmbeddedRig/deploy
docker compose up --build --wait     # the first build takes a few minutes
./smoke-test.sh                      # flashes a firmware into Renode and talks to it
```

**Without building:** each release has its images on GitHub, for x86-64. Check out its tag, put these lines
into `.env`, and use `docker compose pull` and `docker compose up --no-build --wait`:

```sh
EMBEDDEDRIG_IMAGES=ghcr.io/clomann/
EMBEDDEDRIG_VERSION=0.2.0
```

The image of `logic2` isn't published, and the published `embeddedrig` can't drive a Saleae, because both
would contain Saleae's software. For a Saleae build the images yourself.

Then connect an MCP client, e.g. `claude mcp add --transport http embeddedrig
http://127.0.0.1:8765/mcp`, and ask it for the targets; or use the CLI in the container:

```sh
docker compose exec embeddedrig embeddedrig describe dummy-firmware-renode
docker compose exec embeddedrig embeddedrig console dummy-firmware-renode send version --expect 'fw=\S+'
```

**The server has no login.** Whoever reaches it can flash and reset the targets, so it is
published on the host's loopback only. From another machine use a tunnel: `ssh -L
8765:127.0.0.1:8765 bench-host`.

## Your firmware and your profiles

- **Images** go into `workspace/`, or into the folder that `WORKSPACE` names. Every container sees
  it as `/workspace`, so `/workspace/app.hex` means the same file everywhere.
- **Profiles** go into `profiles/`, or into the folder that `BENCH_PROFILES` names, e.g. one in your
  firmware's repo, with the subfolders `benches`, `boards`, `targets` and `apis`. They are used on
  top of the simulated bench's, and win over one of the same name. Restart after a change:
  `docker compose restart embeddedrig`.
- **Builds** need your toolchain, which this image doesn't have: build elsewhere and flash the
  file, or put the toolchain in [a tool container](#tools).

git ignores both folders. The variables can stand in a file `.env` in this folder.

## A real board

This needs a Linux host: Docker on macOS and Windows can't hand a USB probe to a container.

1. Let containers without root open the probe, with a udev rule on the host, e.g. for an ST-LINK in
   `/etc/udev/rules.d/60-debug-probe.rules` (for a Saleae the vendor is `21a9`), then
   `sudo udevadm control --reload && sudo udevadm trigger`:

   ```
   SUBSYSTEM=="usb", ATTR{idVendor}=="0483", MODE="0666"
   ```

2. Name the probe and the chip in `.env`, by OpenOCD's own scripts:

   ```sh
   COMPOSE_FILE=compose.yml:compose.hardware.yml
   OPENOCD_INTERFACE_CFG=interface/stlink.cfg
   OPENOCD_TARGET_CFG=target/stm32f4x.cfg
   # OPENOCD_ADAPTER_SERIAL=...       # with several probes
   # OPENOCD_DUAL_CORE=1              # both cores of an STM32H7 (interface/stlink-dap.cfg)
   # COMPOSE_PROFILES=saleae          # with a Saleae analyzer
   ```

3. Describe the bench and the board. The serial port is the board's name under
   `/dev/serial/by-id`, seen at `/host/dev`:

   ```yaml
   # profiles/benches/desk.yaml
   bench: desk
   resources:
     probe:   { type: debug_probe, backend: openocd, host: openocd }
     console: { type: serial_port, path: /host/dev/serial/by-id/usb-... }
   ```

   ```yaml
   # profiles/boards/my-board.yaml
   board: my-board
   ```

   ```yaml
   # profiles/targets/my-firmware.yaml
   target: my-firmware
   board: my-board
   bench: desk
   capabilities:
     flash:   { driver: openocd, resource: probe }
     reset:   { via: flash }
     console: { driver: serial_console, resource: console, baud: 115200 }
     debug:   { driver: embedded-debugger-mcp }
   gdb: { resource: probe, port: 3333 }
   ```

4. Start it and check:

   ```sh
   docker compose up --build --wait
   docker compose exec embeddedrig embeddedrig bench-status desk
   docker compose exec embeddedrig embeddedrig flash my-firmware --image /workspace/app.elf
   ```

`openocd` exits while there is no probe, and Docker keeps starting it until there is one. After a
probe or an analyzer was unplugged and plugged in again, restart its service: `docker compose restart
openocd` (or `logic2`).

**Saleae.** `logic2` runs the automation server. To look at signals yourself, `docker compose exec
logic2 logic2-mode ui` opens the Logic 2 app in a browser on `http://127.0.0.1:6080/vnc.html`; it
closes after 15 minutes without a viewer. The image contains Saleae's software, downloaded when you
build it: don't publish it.

## Tools

A board's own command line tools, such as its flashing tool or its compiler, run in containers of
their own, and EmbeddedRig uses them over SSH
([decision 0013](../doc/design_decisions/0013-tool-hosts.md)). So a new board needs profiles and
perhaps a tool container, but no other EmbeddedRig image.

**Ready to use:** `esp-tools` in `compose.hardware.yml` has `esptool` for ESP8266 and ESP32 boards. Start it
with `COMPOSE_PROFILES=esp`, or `--profile esp`, and name it in your profiles:

```yaml
# profiles/benches/desk.yaml
resources:
  esp-tools: { type: tool_host, ssh: tools@esp-tools, login: /run/tool-login }
  uart: { type: serial_port, path: /host/dev/serial/by-id/usb-... }
```

```yaml
# profiles/targets/my-esp.yaml
capabilities:
  flash:
    driver: cli-tool
    runs_on: esp-tools
    resource: uart
    exe: esptool
    base_address: 0
    verifies: true
    commands:
      flash:      ["{exe}", "--port", "{path}", "write-flash", "{base_address}", "{image}"]
      reset_hard: ["{exe}", "--port", "{path}", "--after", "hard-reset", "run"]
  reset:   { via: flash }
  console: { driver: serial_console, resource: uart, baud: 115200 }
```

**A chip's own USB port** (ESP32-S2, S3, C3 and others) disappears with each reset. The console takes it up again
when it is back; what the board prints until then is lost. Name such a port by its place, with
`/host/dev/serial/by-path/...`, as the chip's bootloader has another name in `by-id` than your firmware.

**Your own:** build on the base image, which only has the SSH server, and extend the service `tools`:

```dockerfile
# my-tools/Dockerfile
FROM embeddedrig-tools
USER root
RUN apt-get update && apt-get install -y --no-install-recommends cmake gcc-arm-none-eabi
USER tools
```

```yaml
# compose.override.yml, next to compose.yml: Compose reads it by itself
services:
  arm-tools:
    extends: { file: compose.yml, service: tools }
    profiles: !reset []
    image: my-arm-tools
    build: !override
      context: ../../my-tools
      additional_contexts: { embeddedrig-tools: "service:tools" }
```

With `runs_on: arm-tools` a target's `build` then runs there. Any other image works too, if it has an
OpenSSH server and bash, runs [`tool-host`](tools/tool-host) as its command and a user with the number 1000.

The containers share the workspace, so `/workspace/...` is the same file in each. A container that opens a
serial port also needs `/dev:/host/dev` and the `device_cgroup_rules` of `esp-tools`. EmbeddedRig closes its
console on the port while the tool runs, and stops the tool when time is up.

`tools/check.sh` starts `esp-tools` and runs `esptool` in it, without a board.

## Single services in your own deployment

A bigger deployment can take services from here with Compose's `extends`:

```yaml
services:
  openocd:
    extends: { file: EmbeddedRig/deploy/compose.hardware.yml, service: openocd }
```

An image that should have EmbeddedRig in it takes over `/opt/embeddedrig`, which holds all of it: the
Python environment, the debugger and the simulated bench's profiles. That image must be based on
Ubuntu 24.04 with `python3`:

```dockerfile
FROM my-image
COPY --from=embeddedrig:local /opt/embeddedrig /opt/embeddedrig
ENV PATH="/opt/embeddedrig/bin:${PATH}" \
    EMBEDDEDRIG_PROFILES=/etc/embeddedrig/profiles:/opt/embeddedrig/profiles \
    EMBEDDEDRIG_STATE_DIR=/var/lib/embeddedrig
CMD ["embeddedrig", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8765"]
```

Its user needs write access to `/var/lib/embeddedrig` and the group `dialout` for serial ports. For tool
containers it also needs `openssh-client` and the volume `tool-login`.
