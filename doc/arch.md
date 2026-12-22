# Architecture

![EmbeddedMCP architecture](images/architecture.png)

The source of the diagram is [images/architecture.drawio](images/architecture.drawio). Edit it in draw.io and re-export the PNG:

```sh
drawio -x -f png -s 2 -b 10 -o doc/images/architecture.png doc/images/architecture.drawio
```

## Layers

| Layer | Role |
|---|---|
| **Front ends** | MCP server, pytest plugin and CLI. They contain no logic of their own and call the same core library, so an agent session can be replayed as a test. Clients of the MCP server, such as the control panel (`embedmcp_panel`), sit above them and reach the core only over MCP. |
| **Core library** | Targets and states, leases, resource sessions, config loading, journal, actions and safety gating, result and error types, test runs (a target's bench suite in its own pytest process), plus the factories that pick concrete implementations. |
| **Bench capabilities** | How we reach the board: flashing, reset, debug, console, build and instruments. Generic interfaces sit on top; tool-specific backends sit below. |
| **Device interfaces** | What the product itself offers: device API operations and the updater, on top of protocols (REST/JSON, text commands), on top of transports (HTTP, serial). |
| **Hardware** | Bench hardware, the real target, Renode (planned) and the dummy device simulator. |

## Extension points

Factories choose every implementation from the YAML profiles, the host OS and what is
available. In the diagram, each green bar is a factory, and the stack of cards below it holds the
interchangeable implementations it chooses from, several per layer and one per target or tool. New backends, transports, protocols, API providers and updaters register as Python
entry points. Adding a board, tool or interface is new configuration and possibly a plugin; the
core and the MCP tools don't change.

## Planned

Dashed boxes and arrows in the diagram are proposed and not built yet:

- **Renode** ([decision 0002](design_decisions/0002-renode-virtual-bench.md)): a simulated MCU
  that runs real firmware. A `renode` backend reaches it through Renode's monitor port (flash,
  reset, power, GDB); the device transports reach the firmware through a TAP device (HTTP) and a
  UART socket. Serial ports also accept `socket://host:port` for this. A Zephyr dummy firmware
  in Renode becomes EmbeddedMCP's regression bench and later replaces the Python simulator.
- **embedded-debugger-mcp** ([decision 0003](design_decisions/0003-embedded-debugger-mcp-for-debugging.md)):
  a separate MCP server for interactive debugging, next to ours rather than inside it. It
  attaches to the GDB port of OpenOCD or Renode; `embedmcp hold` keeps our lease on the target
  while it runs.

## Deployment

![EmbeddedMCP deployment](images/deployment.png)

Source: [images/deployment.drawio](images/deployment.drawio), exported like the architecture
diagram.

On the home lab the bench hangs off a Linux host, because Docker on macOS can't hand a USB
probe to a container. The host runs Docker Compose services on one network:

- **openocd** is one long-running OpenOCD that owns the probe. EmbeddedMCP sends flash, verify,
  erase and reset to its Tcl port (the `openocd` backend with a resource of `backend: openocd`
  and a `host`), and a debugger in the `dev` container connects to its GDB port. While GDB is
  attached, EmbeddedMCP's operations fail with `target_busy` instead of disturbing the session.
- **embedmcp** runs `embedmcp serve` over streamable HTTP, published on the host's loopback
  only; an agent on the dev machine reaches it through an SSH tunnel. It reads the serial ports
  itself (the host's `/dev` is mounted at `/host/dev`) and owns the leases and the journal, so
  all access to the bench goes through this one process.
- **logic2** runs Saleae's headless Logic 2 automation server and owns the logic analyzer.
  EmbeddedMCP's `saleae` backend talks gRPC to it; the server writes exports to a volume that
  both containers mount at the same path (`export_dir`).
- **renode** runs Renode with simulated MCUs (decision 0002). EmbeddedMCP's `renode` backend
  drives it through the monitor port, and the console reaches a simulated UART as
  `socket://renode:PORT`. It reads images from `/workspace` like OpenOCD.
- **dev** is the IDE with the toolchain.

Images and sources live in `/workspace`, at the same path in every container, so a path in a
command needs no translation. The dev machine deploys with Ansible from the bench-host project,
which builds EmbeddedMCP into a wheel from a checkout; the lab host needs no checkout. What
differs between hosts (probe serial, console port, analyzer ID) comes from the bench-host `.env`,
not from edited profiles. The oscilloscope (SCPI over the LAN) comes later.

## Dummy target

Everything target-specific is a dummy for now: board facts, REST endpoints, the IAP flow, text
command format and wiring. The IAP flow is shaped like the CAN sniffer firmware's, so its
profile is close to the real one. Development runs against the dummy device simulator (local
REST + IAP server and a pty text-command responder) and the `dummy` backends. A real
target only adds profiles. See [PLAN.md](../PLAN.md) for details.

Planned ([decision 0002](design_decisions/0002-renode-virtual-bench.md)): a small Zephyr dummy
firmware running in Renode replaces the Python simulator and the `dummy` backends, so every
scenario runs through the real backends and transports. The simulator stays until the
firmware has shown that it is fast enough on Linux and on the Mac.
