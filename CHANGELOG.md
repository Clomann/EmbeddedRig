# Changelog

Versions follow [Semantic Versioning](https://semver.org). Before 1.0 a minor version may change
profiles and interfaces; this file says so.

## Unreleased

- **Boards on the chip's own USB port**, such as an ESP32-S3: the console survives that its port disappears
  with a reset, and flash and reset wait until the port is back. Before, the console stayed dead until the
  target was released. Tried on an ESP32-S3: flash, reset and console.

## 0.1.0

The first release. EmbeddedRig builds, flashes, runs and tests firmware on a board or in simulation, for
developers, AI agents (MCP) and CI (pytest, CLI) alike.

### What it does

- **Targets as YAML profiles:** bench, board, target and device API. Profiles can come from several
  folders. Leases let several people, agents and CI jobs share a bench.
- **Build, flash, reset, console:** probe-rs, OpenOCD, Renode, or any command line tool the profile
  describes; one image per core where a chip has several. Tools can run on another host or in a container
  of their own, over SSH.
- **Device interfaces:** REST and text commands over a serial line from one description of the API, also
  imported from OpenAPI. Software updates over the device's own API or MCUmgr.
- **Debugging:** breakpoints, stepping, registers and memory through embedded-debugger-mcp; crash dumps
  and addresses resolved to source lines.
- **Instruments:** Saleae logic analyzer with UART, SPI, I2C and CAN decoding, CAN adapters, switched
  power (USB hubs, smart plugs, your own command).
- **Tests:** a pytest plugin with a `target` fixture, comparison of two firmware builds, and a journal that
  turns a session into a pytest file.
- **Deployment:** a bench in containers, without hardware in one command (`deploy/`).

### Tried on real hardware

- STM32H745 (dual core) with ST-LINK and OpenOCD: flash, reset, power cut and cold boot, REST, the
  firmware's own update, debugging both cores.
- ESP8266 over its serial bootloader: build and flash with `esptool` in a tool container, reset, console.

### Tried in simulation or against models only

probe-rs, the serial text API, CAN adapters, smart plugs, the RTT console, MCUmgr updates, OpenAPI import
of a real device's description, and the logic analyzer (against Saleae's simulated devices). Breakpoints
and stepping were tried on firmware in Renode.

### Known limits

- No oscilloscope yet, and no way to drive GPIO pins.
- The server has no login: publish it on localhost only and use an SSH tunnel.
- Runs on Linux and macOS. Real boards in containers need Linux.
- Images are for x86-64. They leave out what contains Saleae's software; build that part yourself.
