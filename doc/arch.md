# Architecture

![EmbeddedRig architecture](images/architecture.png)

The source of the diagram is [images/architecture.drawio](images/architecture.drawio). Edit it in draw.io and re-export the PNG:

```sh
drawio -x -f png -s 2 -b 10 -o doc/images/architecture.png doc/images/architecture.drawio
```

## Layers

Folders mirror the layers; paths are under `src/embeddedrig/` unless they say otherwise.

| Layer | Folder | Role |
|---|---|---|
| **Front ends** | `frontends/` (`mcp_server`, `pytest_plugin`, `cli`); the control panel in `src/embeddedrig_panel/` | MCP server, pytest plugin and CLI. They contain no logic of their own and call the same core library, so an agent session can be replayed as a test. Clients of the MCP server, such as the control panel (`embeddedrig_panel`), sit above them and reach the core only over MCP. |
| **Core library** | `core/` | Targets and states, leases, resource sessions, config loading, journal, actions and safety gating, result and error types, test runs (a target's bench suite in its own pytest process), ELF reading (symbols, source lines, memory use, Cortex-M fault dumps), signal measurements and protocol decoders on captured samples ([decision 0005](design_decisions/0005-protocol-decoders-in-the-core.md)), plus the factories that pick concrete implementations. |
| **Bench capabilities** | `bench/` (`capabilities/` the interfaces, `backends/` below them) | How we reach the board: flashing, reset, debug, console, build and instruments. Generic interfaces sit on top; tool-specific backends sit below. |
| **Device interfaces** | `device/` (`api/`, `updaters/`, `protocols/`, `transports/`) | What the product itself offers: device API operations and the updater, on top of protocols (REST/JSON, text commands, SMP), on top of transports (HTTP, serial). On the console's serial port, the console is the transport ([decision 0014](design_decisions/0014-one-port-for-console-and-interface.md)). |
| **Hardware and external programs** | `simulators/` (the dummy device simulator); `third_party/` (external projects as submodules, never imported); `profiles/` describes the rest | Bench hardware, the real target, Renode, the dummy device simulator, and programs we call such as embedded-debugger-mcp. |

Mocks and fakes for tests (`fake_uhubctl`, ...) live in `testing/`.

## Extension points

Factories choose every implementation from the YAML profiles, the host OS and what is
available. In the diagram, each green bar is a factory, and the stack of cards below it holds the
interchangeable implementations it chooses from, several per layer and one per target or tool. New backends, transports, protocols, API providers and updaters register as Python
entry points. Adding a board, tool or interface is new configuration and possibly a plugin; the
core and the MCP tools don't change.

## Renode and the debugger

- **Renode** ([decision 0002](design_decisions/0002-renode-virtual-bench.md)): a simulated MCU
  that runs real firmware. The `renode` backend reaches it through Renode's monitor port (flash,
  reset); the device transports reach the firmware through a TAP device (HTTP) and a UART
  socket, as serial ports also accept `socket://host:port`. Our Zephyr dummy firmware runs
  there with its REST API, test API and the update with MCUboot.
- **embedded-debugger-mcp** ([decision 0003](design_decisions/0003-embedded-debugger-mcp-for-debugging.md),
  [decision 0006](design_decisions/0006-embedded-debugger-mcp-as-the-debug-backend.md)): the
  debugger, in `third_party/` as a submodule (our fork adds a plain-GDB backend), and the
  backend of the debug capability. MCP, pytest and the CLI all debug through the core, with
  leases, the journal and safety gating; no agent talks to it directly. Its top side is one
  wrapper in `bench/backends/embedded_debugger_mcp/`, which starts it per session as an MCP
  server over stdio and keeps all knowledge of its tools and result texts; its bottom side is
  the profile's `gdb` block and the GDB servers of the bench (OpenOCD's, one per core, or
  Renode's). A mode switch (`managed`, `direct`) hands the GDB ports to a debugger outside
  EmbeddedRig, such as the IDE's. What needs only the ELF stays ours and needs no target:
  `elf_symbolize`, `elf_size_report` and `fault_decode` (a Cortex-M fault dump from a log).

## Flashing tools

`probe-rs` and `openocd` have backends of their own. Any other tool with a command line needs only
its command templates in the target profile (`driver: cli-tool`), such as `esptool` for a UART
bootloader. A tool whose bench resource is a serial port gets the port to itself: `flash` and `reset`
close the console and the interfaces on it first and open the console again afterwards, so the output
in between, such as a boot message, is not captured.

## Power switches

One `power` capability (on, off, cycle) with one backend per kind of switch
([decision 0004](design_decisions/0004-power-switches.md)): `command` for anything with a
command line, such as a home-made relay board; `uhubctl` for a port of a managed USB hub;
`renode` for the simulated machine. A bench names each outlet as a resource of type
`power_switch` with the backend that switches it, so one lease covers one outlet; a target
names its outlet and what else loses power with it, such as a probe and a USB-UART on the same
USB cable, which EmbeddedRig closes before the cut and waits for after it. `power`, `reset` and
`flash` can also wait until the device itself answers, through the `health` request of one of its
interfaces. Checked on a real managed hub, on a free port and on a board's supply. `labgrid` switches
smart plugs and power strips on the network with labgrid's drivers
([decision 0008](design_decisions/0008-labgrid-for-bench-drivers.md)); no real plug has been tried.

## CAN

A CAN bus is a capability like the console: `python-can` opens the adapter, a thread buffers every
frame, and tools read with cursors
([decision 0011](design_decisions/0011-can-bus.md)). No real adapter has been tried.

## Planned

Dashed boxes, and what follows "planned:" in a box, are not built yet:

- **Oscilloscope** over SCPI, through labgrid's VISA driver.
- **Scenarios in Renode** (M8 stage 3): the integration scenarios move to the dummy firmware,
  and the Python simulator and the `dummy` backends go.

### labgrid for the bench drivers

[labgrid](https://github.com/labgrid-project/labgrid) becomes a library inside our process, below
the capability interfaces ([decision 0008](design_decisions/0008-labgrid-for-bench-drivers.md)).
Its drivers offer a serial console and network power switches (built), and later the oscilloscope.
Our OpenOCD and Saleae backends become labgrid drivers if upstream wants them. The front ends, the core with its leases, the device interfaces and the profiles don't
change. This is the target, not what is built today:

![Target architecture with labgrid](images/architecture-labgrid.png)

Source: [images/architecture-labgrid.drawio](images/architecture-labgrid.drawio), exported like the
architecture diagram. It replaces that diagram when the migration (M9) is done.

## Deployment

![EmbeddedRig deployment](images/deployment.png)

Source: [images/deployment.drawio](images/deployment.drawio), exported like the architecture
diagram.

EmbeddedRig needs none of this: it also runs directly on the machine the bench is attached to.
This is one way to share a bench, on a Linux host, because Docker on macOS can't hand a USB probe
to a container. The container files and two Compose files are in [`deploy/`](../deploy/README.md)
([decision 0012](design_decisions/0012-deployment-in-this-repo.md)). `compose.yml` starts
**embeddedrig** and **renode**, a complete bench without hardware; `compose.hardware.yml` adds the
other services for a real board. They share one network:

- **openocd** is one long-running OpenOCD that owns the probe. EmbeddedRig sends flash (followed
  by a reset, so that the target runs), verify, erase and reset to its Tcl port (the `openocd`
  backend with a resource of `backend: openocd` and a `host`); debuggers connect to
  its GDB ports, one per core. While GDB is attached, EmbeddedRig's operations fail with
  `target_busy` instead of disturbing the session.
- **embeddedrig** runs `embeddedrig serve` over streamable HTTP, published on the host's loopback
  only; an agent on the dev machine reaches it through an SSH tunnel. It reads the serial ports
  itself and owns the leases and the journal, so
  all access to the bench goes through this one process. The image also holds
  embedded-debugger-mcp, which the debug capability starts for each session, with its safety
  switches from the target profile.
- **logic2** runs Saleae's headless Logic 2 automation server and owns the logic analyzer.
  EmbeddedRig's `saleae` backend talks gRPC to it; the server writes exports to a volume that
  both containers mount at the same path (`export_dir`).
- **renode** runs Renode with simulated MCUs (decision 0002). EmbeddedRig's `renode` backend
  drives it through the monitor port, and the console reaches a simulated UART as
  `socket://renode:PORT`. It reads images from `/workspace` like OpenOCD.
- **tool containers** have a board's command line tools, such as `esptool` in `esp-tools` or a
  compiler. EmbeddedRig runs them over SSH where a capability says `runs_on`
  ([decision 0013](design_decisions/0013-tool-hosts.md)), so its own image stays the same for every
  board. They share the workspace, the serial ports and one login, a volume.
- **dev** stands for whatever else a host runs next to them, e.g. an IDE with the toolchain that
  debugs through OpenOCD's GDB ports. It isn't part of `deploy/`.

Images and sources live in `/workspace`, at the same path in every container, so a path in a
command needs no translation. What differs between hosts stays out of this repo: the bench's own
profiles are a second profiles folder on top of the shipped ones, and Compose reads the probe, the
chip and the folders from variables. A host's own deployment takes services from `deploy/` with
`extends` and adds its toolchain as a tool container, or copies `/opt/embeddedrig` into its image. The oscilloscope (SCPI over the LAN) comes later.

## Dummy target

Everything target-specific is a dummy for now: board facts, REST endpoints, the IAP flow, text
command format and wiring. The IAP flow is shaped like the CAN sniffer firmware's, so its
profile is close to the real one. Development runs against the dummy device simulator (local
REST + IAP server and a pty text-command responder) and the `dummy` backends. A real
target only adds profiles. See [PLAN.md](../PLAN.md) for details.

The Zephyr dummy firmware ([decision 0002](design_decisions/0002-renode-virtual-bench.md)) runs
in Renode with the same REST API, test API and update; A/B tests run the same scenarios on it
and on the simulator. Planned: it replaces the Python simulator and the `dummy` backends, so
every scenario runs through the real backends and transports. The simulator stays until the
firmware has shown that it is fast enough on Linux and on the Mac.
