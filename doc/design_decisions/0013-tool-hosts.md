# 0013: Board-specific tools run on tool hosts, over SSH

- Status: accepted
- Date: 2026-12-27

## Context

A new board should need profiles only. That holds for programs that own hardware and have a network
interface: OpenOCD, Logic 2 and Renode run in containers of their own. It doesn't hold for command line
tools, such as `esptool` or a compiler. EmbeddedRig starts them itself, so they had to be in its own
image or on its host:

- a board with another flashing tool meant another EmbeddedRig image,
- a toolchain image had to take over EmbeddedRig (`/opt/embeddedrig`, decision 0012), which ties both to
  one distribution and Python version,
- a published image could never have the tools everybody needs.

## Decision

- **A capability can name where its tool runs**: `runs_on`, a bench resource of type `tool_host`. Without
  it the tool runs next to EmbeddedRig, as before.
- **EmbeddedRig reaches a tool host over SSH.** The drivers that start a tool (`command`, `cli-tool`,
  `probe-rs`, `openocd` without a server) share that one path, `bench/tool_host.py`. The factory rejects
  `runs_on` for any other driver instead of ignoring it.
- **`deploy/tools` has the containers**: `base`, an SSH server that runs without root, and tools on top of
  it, the first being `esp`. Others build on `base` in their own repo.
- **Files aren't copied.** Images, the build's folder and serial ports have the same path on both sides,
  the rule that `/workspace` already follows.
- **A tool ends with its operation.** When time is up, or EmbeddedRig or the connection is gone, the
  command and what it started are stopped. Otherwise a stuck flashing tool would keep the serial port.
- **A tool host isn't leased.** It is a place, not a device: several targets may use it at a time. The
  board and its serial port are leased as always.

### Login

The first tool container to start makes the keys, in a volume that EmbeddedRig mounts read-only. Only
that key may log in, no password, no forwarding, no terminal. The host keys are checked. A tool host that
isn't a container uses the SSH configuration of whoever runs EmbeddedRig.

## Alternatives

- **The Docker socket in EmbeddedRig's container** (`docker exec` or `docker run`). No server in the tool
  containers, but whoever reaches EmbeddedRig, which has no login, would be root on the host.
- **A small HTTP service of our own.** It would need its own streaming, exit codes, cancelling and
  login, all of which SSH has. SSH also reaches a PC that is no container.
- **Tools in a volume** that is put on EmbeddedRig's `PATH`. Works for single files, not for tools that need
  libraries or another distribution.
- **An MCP server per tool**, like embedded-debugger-mcp. Right for an interactive tool with state; too much
  for one that runs once and exits.

## Limits

- The tool containers of a bench share one login, and each can read it. They are on one private network
  and as trusted as each other; use a volume per container where they aren't.
- A tool host needs an SSH server and bash. Tried with Debian containers and, in the tests, with macOS.
  Windows would need paths translated.
- Each call opens a connection, about 0.15 s.
- Outlets (`power_switch` resources) still run their command next to EmbeddedRig.

## Checked

An ESP8266 on a Linux host: built with PlatformIO and flashed with `esptool` in a tool container, with
EmbeddedRig's image unchanged and the console on the same serial port. The tests run against a real SSH
server started by the containers' own script; CI starts the `esp` container and runs `esptool` in it.
