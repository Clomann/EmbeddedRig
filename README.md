# EmbeddedRig

Generic MCP server and test library for embedded integration tests: build, flash, console,
device APIs (REST, text commands), software update and bench instruments, all behind
replaceable, factory-selected implementations.

- Plan: [PLAN.md](PLAN.md)
- Architecture: [doc/arch.md](doc/arch.md)

## Use cases

A developer, an AI agent and CI use one core library, through the CLI, the MCP server and the pytest
plugin. They can share a bench: whoever uses a target holds a lease on it, so nobody flashes it in the
middle of someone else's test. What can do lasting damage, such as erasing the whole flash, has to be
allowed in the target's profile and confirmed.

**Develop and debug firmware:** build, flash and watch it run, on a board or in simulation. The
operations are the same for both; a target's YAML profile says what is behind them.

![Use case diagram: a developer or an AI agent builds and flashes firmware, watches the console, calls the device's API, debugs the running firmware, traces a crash to its source line, and checks signals and CAN traffic](doc/images/use-cases-develop.png)

**Test firmware:** turn what you tried in a session into a pytest test, and run it again in CI
without an agent.

![Use case diagram: a developer or an AI agent turns a session into a test; they and CI run bench suites, which can compare two firmware builds, and test software updates, also with a corrupt image or a power cut](doc/images/use-cases-test.png)

Not all of this has been tried on real hardware yet: signals and CAN traffic have only run in
simulation. [Status](#status) has the details.

The diagrams' sources are [use-cases-develop.drawio](doc/images/use-cases-develop.drawio) and
[use-cases-test.drawio](doc/images/use-cases-test.drawio), exported like the
[architecture diagram](doc/arch.md).

## Status

Early (0.3.0, see the [changelog](CHANGELOG.md)), and in use on one lab bench.

- **Tried on a real board** (dual-core STM32H745 over ST-LINK and OpenOCD): flashing each core,
  reset, power cuts through a USB hub, also during an update, REST, the firmware's own update over HTTP,
  and debugging. An
  ESP8266 over its serial port: build and flash with tools in a container of their own, console. An
  ESP32-S3 on its own USB port: flash, reset, console, text commands on the console's port, and with Zephyr
  and MCUboot updates through MCUmgr.
  The RTT console on the STM32H745, with Zephyr's shell.
- **Experimental:** tested in simulation only, so it may not work on your hardware, and how it is configured
  may still change (see [What stays the same](#what-stays-the-same)). Reports are welcome.

  | Feature | Tested against |
  |---|---|
  | Flashing and RTT with probe-rs | a fake probe-rs |
  | CAN (`python-can`) | python-can's virtual bus |
  | Decoding and measuring what the logic analyzer captured | the dummy device and Saleae's simulated devices; a real Saleae captured, but not yet from wired signals |
  | GPIO lines (`gpio_set`, `gpio_get`) | the dummy device |
  | Bench supplies over SCPI, `power_measure` | a simulated supply |
  | Smart plugs and network power strips through labgrid | a simulated plug |
  | Operations imported from an OpenAPI description | the dummy device's description |
- **Not there yet:** oscilloscopes. See the milestones in [PLAN.md](PLAN.md).

The profiles in this repo describe a simulated dummy device and firmware running in Renode, so
everything below can be tried without hardware.

## Quick start

With Python 3.11 or newer, on Linux or macOS. The package has example profiles for a simulated device:

```sh
python3 -m venv venv && . venv/bin/activate
pip install 'embeddedrig[serial,http] @ https://github.com/Clomann/EmbeddedRig/releases/download/v0.3.0/embeddedrig-0.3.0-py3-none-any.whl'
embeddedrig-dummy-device run --env-file device.env >/dev/null &     # the simulated device
sleep 1; . ./device.env
embeddedrig ensure-state dummy-device app                    # build, flash, reset, wait for the boot
embeddedrig console dummy-device send version --expect 'fw=\S+'
kill %1
```

For your own board, write its profiles ([deploy/README.md](deploy/README.md#a-real-board) has a small
set) and put them into `./profiles`, or name their folder with `--profiles`. The bench in containers and
its published images are described there too.

## Setup for development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest && lint-imports && ruff check src tests
```

## Testing

The dummy device simulator is the regression bench: it runs everywhere, needs no hardware, and
every feature is tested against it end to end.

- **Prefer end-to-end and A/B tests over many unit tests.** A solo developer can't keep track
  of hundreds of small tests. A few scenario tests through the MCP tools catch more and stay
  readable.
- **A/B tests** run the same scenario on two variants and compare the outcomes: two firmware
  builds, REST vs. text commands, before vs. after an update.
- **Unit tests** only where logic is hard to reach end to end (factory selection, config
  validation, parsers).

```sh
pytest -n 4 --dist loadfile          # everything, in four processes (about a minute)
pytest -n 4 --dist loadfile --gate   # the fast gate: only the scenarios through the bench layer
RENODE_HOST=... RENODE_SHARED_DIR=... pytest --run-renode   # and those that need a running Renode
```

On Linux `tests/renode-up.sh` starts a Renode for them on the same machine, with the simulated
Ethernet that the dummy firmware needs; then `pytest --run-renode -m renode` needs no variables.
CI does the same on GitHub's runners, so it depends on no lab server.

The smoke test in `tests/hardware` checks a real board through its target profile: bench, device
API, flashing, console and a power cut. It flashes the board and switches its power;
`-k "bench or answers"` only reads:

```sh
pytest tests/hardware --run-hardware --embeddedrig-profiles DIR --embeddedrig-target NAME --embeddedrig-image IMAGE
```

## Use

```sh
embeddedrig targets                  # list targets from ./profiles (or --profiles DIR / $EMBEDDEDRIG_PROFILES;
                                     # with neither, the examples in an installed package)
embeddedrig describe dummy-device    # capabilities, chosen implementations or why none fits
embeddedrig bench-status             # which bench resources are present (of one bench or target: name it)
embeddedrig registry                 # installed implementations
embeddedrig profiles                 # profiles after validation and ${VAR} expansion, with source files
embeddedrig leases                   # who holds each target and bench resource
embeddedrig journal --limit 20       # recent operations by every server, test run and CLI call
embeddedrig journal-export dummy-device > test_session.py   # those operations as a pytest replay
embeddedrig serve                    # MCP server on stdio
embeddedrig serve --transport streamable-http --port 8000   # over HTTP, for remote clients
```

`--profiles` and `$EMBEDDEDRIG_PROFILES` also take several folders, separated like `PATH`. The first
one that has a profile of a name wins, so a bench can keep its own profiles outside this repo, on
top of the ones shipped here: `EMBEDDEDRIG_PROFILES=~/my-bench/profiles:~/EmbeddedRig/profiles`.

**In containers.** [`deploy/`](deploy/README.md) starts a complete bench without hardware, EmbeddedRig
and Renode, with one command, and with a second Compose file one for a real board (Linux):

```sh
git submodule update --init
cd deploy && docker compose up --build --wait && ./smoke-test.sh
```

The HTTP server has no login: whoever reaches it can flash, reset and power the targets. It
listens on `127.0.0.1` by default; from another machine use an SSH tunnel (`ssh -L
8000:127.0.0.1:8000 lab-host`). `--host 0.0.0.0` opens it to the network, e.g. inside a container
whose port is published on the host's loopback only, and prints a warning. Requests to a host name
other than `localhost` or the server's own address are refused, against web pages that reach the server
through a browser; `--allowed-host NAME` adds a name. Why there is no login:
[decision 0019](doc/design_decisions/0019-no-login-for-the-server.md).

Driving a target (here the dummy device; start `embeddedrig-dummy-device` and export what it
prints first):

```sh
embeddedrig ensure-state dummy-device app                     # build, flash if needed, reset, wait for boot
embeddedrig console dummy-device send version --expect 'fw=\S+'
embeddedrig build dummy-device --variant v2
embeddedrig flash dummy-device                                # the last build's image; the target then runs it
embeddedrig reset dummy-device --expect 'ready \(fw 2\.0\.0\)'
embeddedrig reset dummy-device --wait 20                      # until the device answers over its network interface
embeddedrig console dummy-device read --duration 2
embeddedrig call dummy-device set_mode mode=measure --via test_api  # an operation of the device API
embeddedrig capture dummy-device PWM_OUT --duration 0.02       # logic analyzer: frequency, duty cycle
embeddedrig measure dummy-device PWM_OUT --duration 0.02       # periods, pulse widths, edges, levels
embeddedrig decode dummy-device uart rx=PWM_OUT baud=2000      # protocol frames: uart, spi, i2c, can
embeddedrig update dummy-device --version 2.0.0                # the device's own update path (REST + IAP)
embeddedrig test dummy-device --image new.bin --baseline old.bin  # the target's bench suite (exit 1 on a failure)
```

`flash`, `reset` and `power` take `--wait SECONDS` (`wait_s` in MCP and in bench suites): the
operation then returns once the device answers the `health` request of an interface (e.g.
`rest: { transport: http, health: /api/health, ... }`) and says after how long it did, or fails with
`timeout`. It suits a target without a console; one with a console shows its boot with `--expect`.

A target whose flash takes several images, such as one per core, names their `slots`:

```yaml
flash:
  driver: openocd
  resource: probe
  slots:
    cm7: { base_address: 0x08020000, image: /workspace/fw/cm7-signed.bin }   # image: a path or a build artifact
    cm4: { base_address: 0x08100000, image: /workspace/fw/cm4.elf }          # an ELF carries its own addresses
```

`embeddedrig flash TARGET --slot cm4` flashes that slot's image, or the one `--image` names, to its
address. Without `--slot` an image goes to the slot whose image has the same file name; any other
raw `.bin` is refused. A target with one image needs only `base_address` in `flash`, or nothing: the
default is the start of the board's flash.

Bench suites are pytest files that use the plugin's `target` fixture (each method one
operation; a failed one raises `OperationFailed`). A target profile lists them under `tests`;
`embeddedrig test` and the MCP tool `test_run` run one in its own pytest process and report each
test from its JUnit XML. `examples/bench/dummy-device` is one for the dummy device; run
directly, it takes `--embeddedrig-target`, `--embeddedrig-image` and `--embeddedrig-baseline` (needs
`embeddedrig[pytest]`). A test that takes the `via` fixture runs once per device interface of the
target, e.g. over REST and over the serial test API; `@pytest.mark.embeddedrig_ops("set_mode",
"get_status")` narrows that to the interfaces binding those operations.

An exploratory session becomes such a test with `journal_export` (MCP) or `embeddedrig
journal-export TARGET` (CLI): the journaled operations on the target, optionally after a
journal cursor (`--since`) or of one holder (`--holder`), as one test that replays them through
the `target` fixture. Each step must succeed, or fail with the recorded error code, again;
results are not compared, so add assertions where they matter. Failures of the bench or of the
call itself (busy target, bad arguments), `hold` and `test_run` are left out, and listed.

Each command leases the target while it runs; it fails with `target_busy` while an MCP
session holds the target. `--json` prints the full result.

Dangerous steps, such as erasing the whole flash (`flash --erase`), need the target profile's
`safety.allow` and a confirmation: `--yes` in the CLI, `confirm` in MCP. The MCP `flash` tool
asks the user itself when the client supports elicitation.

A board whose flashing tool has no backend here needs no code either: `driver: cli-tool` runs the
commands its profile gives, here for a board with a UART bootloader. The console may use the same
serial port; it lets go of it while the tool runs.

```yaml
capabilities:
  flash:
    driver: cli-tool
    resource: uart        # {path}: its serial port
    exe: esptool
    base_address: 0
    verifies: true        # the flash command checks what it wrote
    commands:
      flash:      ["{exe}", "--port", "{path}", "write-flash", "{base_address}", "{image}"]
      reset_hard: ["{exe}", "--port", "{path}", "--after", "hard-reset", "run"]
  reset:   { via: flash }
  console: { driver: serial-console, resource: uart }
```

A tool can also run on another host or in a container that has it, over SSH: `runs_on` names a bench
resource of type `tool_host`. That works for builds, `cli-tool`, `probe-rs` and `openocd`. Files and serial
ports need the same path on both sides. [`deploy/`](deploy/README.md#tools) has ready containers and a
base for your own, so a board with other tools doesn't need another EmbeddedRig
([decision 0013](doc/design_decisions/0013-tool-hosts.md)).

```yaml
# bench
resources:
  esp-tools: { type: tool_host, ssh: tools@esp-tools, login: /run/tool-login }   # without login: your SSH keys
# target
capabilities:
  build: { driver: command, runs_on: esp-tools, cmd: [pio, run], cwd: /workspace/firmware }
  flash: { driver: cli-tool, runs_on: esp-tools, resource: uart, exe: esptool, commands: { ... } }
```

Power is switched through an outlet: a bench resource of type `power_switch` that names the
backend switching it. A target names its outlet in `capabilities.power` (without a `driver`, a
capability uses the backend its bench resource names), and `powers` lists the bench resources
that lose power with it, such as a probe and a USB-UART on the same USB cable:

```yaml
# bench: port 3 of a managed USB hub at uhubctl's location 1-1 (uhubctl lists the hubs)
dut-power: { type: power_switch, backend: uhubctl, location: "1-1", port: 3 }
# or a relay board's command line tool (state: optional; on/off or exit code 0/1)
relay-2:   { type: power_switch, backend: command, on: "relayctl 2 on", off: "relayctl 2 off", state: "relayctl 2 get" }
# or a smart plug, through one of labgrid's drivers for network power switches
plug:      { type: power_switch, backend: labgrid, model: shelly_gen2, host: "http://192.0.2.7", index: 0 }
# target
capabilities:
  power: { resource: dut-power, powers: [probe, uart-con], powers_timeout: 20 }
```

`embeddedrig power TARGET on|off|cycle [--off-time S] [--wait S] [--expect PATTERN]`, the MCP tool `power`
and `target.power(...)` in a bench suite switch it, with the target's lease like any other
operation. Sessions on the `powers` resources are closed before the power goes; after it
comes back the operation waits until they are present again, as `bench_status` checks them
(at most `powers_timeout` seconds, default 20), and reports when each was (`back`). One that
doesn't come back fails the operation; one that never can, because its configuration is wrong
(an unset variable, a folder as serial port), refuses `on` and `cycle` before anything is
switched. The result has the outlet's `state` when its switch can tell. Power switching is not
gated as dangerous: cutting the power is a normal step on a bench, e.g. to check that an update
survives it.

A board or an instrument can also be **off while nobody uses it**: give its bench resources `power`, and
EmbeddedRig switches the outlet on before an operation needs it, and off after `idle_off` seconds without one
or when the lease ends ([decision 0015](doc/design_decisions/0015-everything-powered-on-demand.md)):

```yaml
uart-con: { type: serial_port, path: ..., power: { switch: dut-power, idle_off: 600 } }
dut-net:  { type: network_endpoint, host: ..., port: 80,
            power: { switch: [dut-power, net-power], idle_off: 600, timeout: 60 } }   # needs both
```

The `uhubctl` backend switches a port of a managed USB hub with
[uhubctl](https://github.com/mvp/uhubctl), which has to be on `PATH`: `location` and `port`
are its `-l` and `-p`; `exact: true` (`-e`) switches only that half of a USB3 hub, `repeat`
is `-r`, and `args` passes any other option. On Linux uhubctl needs a udev rule for the hub
(or root). `embeddedrig.testing.fake_uhubctl` is a fake `uhubctl` with uhubctl's command line
and output, for tests without a hub.

The `labgrid` backend (`pip install 'embeddedrig[labgrid]'`) switches smart plugs and network power
strips: `model` is one of [labgrid's power drivers](https://labgrid.readthedocs.io/en/latest/configuration.html#networkpowerport),
such as `shelly_gen1`, `shelly_gen2`, `tapo`, `tplink`, `netio` or `rest`. A model may need another
package (`tapo` and `tplink`: `python-kasa`) or its login in environment variables. The same backend
offers a console on labgrid's serial driver (`console: { driver: labgrid, ... }`), which also opens
`rfc2217://host:port`.

A bench supply that speaks SCPI over the network is an outlet that also measures:

```yaml
dut-power: { type: power_switch, backend: scpi, host: 192.0.2.8, voltage: 3.3, current: 0.5 }
```

Voltage and current limit are set from here before each switching on, never by an operation. `power_measure`, or
`embeddedrig power TARGET measure --duration 10`, reads voltage, current and power as mean, min and max. For a supply
with several outputs or other commands see the
[backend's description](src/embeddedrig/bench/backends/scpi/__init__.py). Experimental: no real supply has been tried
([decision 0018](doc/design_decisions/0018-bench-supply-as-outlet.md)).

A Renode target switches its simulated machine with
`power: { via: flash }`: off pauses it, on clears the board profile's RAM (`memory.ram`) and
boots it from its flash, as `zephyr-shell-renode` does.

`embeddedrig hold TARGET -- COMMAND ...` keeps the lease while another tool works on the target
outside EmbeddedRig. The command gets the terminal's stdin and stdout; `hold` prints nothing
itself unless it fails, and exits with the command's exit code. Where a debugger connects
comes from the target profile: `gdb: { resource: probe, port: 3333, elf: image_elf }` makes
`target_describe` report the GDB server's address (the resource's host) and the ELF (a build
artifact or a path) with whether it exists. A target with several cores names one server per
core, e.g. `gdb: { cm7: { resource: probe, port: 3333 }, cm4: { resource: probe, port: 3334 } }`,
and `target_describe` reports each by its name.

Debugging goes through the `debug` capability, whose backend is
[embedded-debugger-mcp](third_party/embedded-debugger-mcp) (decision 0006): EmbeddedRig starts
it per session as an MCP server over stdio and connects it to the core's GDB server from the
`gdb` block. A target names it as `debug: { driver: embedded-debugger-mcp }`; the binary is found
on `PATH`, or `exe` names it. Build it with `cargo build --release` in
`third_party/embedded-debugger-mcp`, with `CARGO_TARGET_DIR` outside a synced folder.

```sh
embeddedrig debug dummy-device status regs fault                 # attach (halts the core), the steps, detach
embeddedrig debug T --core cm4 mem 0x0803c343 22 call get_status '{}'  # memory; one of the debugger's tools
embeddedrig debug T break rest.c:handler resume wait 30 status step   # stop where a request arrives
embeddedrig debug-mode T direct -- COMMAND ...                   # the GDB ports for another debugger
```

In MCP the tools are `debug_attach`, `debug_status`, `debug_halt`, `debug_resume`, `debug_step`,
`debug_breakpoint`, `debug_wait`, `debug_registers`, `debug_read_memory`, `debug_fault`,
`debug_call`, `debug_detach` and `debug_mode`; in a bench suite, `with target.debug() as debug:`
and its methods. A session belongs to the target's lease: it stays across MCP calls until
`debug_detach` or the end of the lease, and while it is attached `flash`, `reset` and `power`
fail with `target_busy`. Attaching halts the core, detaching leaves it running. `debug_status`
symbolizes the PC and LR with the core's ELF; `debug_fault` decodes the core's fault status
registers and exception frame as `fault_decode` decodes a log. `debug_breakpoint` sets a
hardware breakpoint at an address or a symbol of the core's ELF (`FILE:SYMBOL` for a static
function several files have, `SYMBOL+OFFSET`), clears or lists them; after `debug_resume`,
`debug_wait` returns once the core halts there, and `debug_step` goes on one instruction.
`debug_call` runs one of the debugger's own tools by name (e.g. `get_status`, `rtt_read`); those
that write memory or flash need the profile's `safety.allow` (`debug.write_memory`,
`debug.flash_erase`, ...) and a confirmation, and the debugger's own configuration is written
for each session from it. The journal export replays a session as `debug = target.debug()` and
its calls. `embeddedrig.testing.fake_embedded_debugger_mcp` stands in for the binary in tests.

`debug_mode direct` is for a debugger outside EmbeddedRig, such as an IDE's GDB: EmbeddedRig
detaches its sessions, so the core's GDB ports are free, and keeps the target's lease (without
the idle timeout), while `flash`, `reset`, `power` and its debug operations are refused, until
`debug_mode managed` or the end of the lease. `target_describe` shows the mode. A CLI process's
lease ends with it, so `embeddedrig debug-mode TARGET direct` holds direct mode while COMMAND runs,
or until Ctrl-C.

The ELF tools read a firmware ELF and need no target, lease or hardware (`pip install -e
'.[elf]'`, pyelftools, part of `dev`; no binutils):

```sh
embeddedrig elf symbolize 0x08001234 0x20000100 --elf build/app.elf  # function+offset, file:line, inlined calls
embeddedrig elf size --target T --memory ram --top 10                # flash and RAM per region, largest symbols
embeddedrig elf fault crash.log --target T --core cm7                # decode a Cortex-M fault dump (or stdin)
```

In MCP they are `elf_symbolize`, `elf_size_report` and `fault_decode`. The ELF is `elf` (a
path, or a build artifact name of the target), else the target's own: the `elf` of its
profile's `gdb` block (`core` picks one of several), else its build's `elf` artifact.

- `elf_symbolize` answers like `addr2line -f -i`: the function or object and the offset into
  it, the source line from DWARF, and the inlined calls (`frames`, innermost first). The Thumb
  bit of a code address is ignored.
- `elf_size_report` counts the load segments: what is programmed, and what RAM holds after
  start-up (copied data, zeroed bss). With a target the regions and their sizes come from its
  board's `memory`, else from Cortex-M's address map (flash below `0x20000000`, RAM above). It
  also gives text/data/bss as GNU `size` counts them, the sections, and the largest functions
  and objects (`filter`: a regex on names, `memory`: one region).
- `fault_decode` is for Cortex-M (ARMv7-M, ARMv8-M Mainline). It reads Zephyr's fault dump,
  `NAME: 0x...` or `NAME = 0x...` lines from a fault handler, or GDB's `info registers`. It
  puts CFSR, HFSR, SFSR and DFSR bits in words (from Zephyr's messages when Zephyr doesn't
  print the registers), says whether MMFAR or BFAR holds the faulting address, decodes xPSR
  and EXC_RETURN, and gives PC and LR's call site as function and source line when an ELF is
  known. On a live core, `debug_fault` (above) reads the same registers.

A serial port's `path` may also be a URL such as `socket://host:port`, as a simulator offers its
UART.

A board without a free UART can have its console on SEGGER RTT, through the OpenOCD that also
flashes it (`openocd-rtt`; the firmware needs SEGGER's RTT code, the host nothing from SEGGER):

```yaml
capabilities:
  console: { driver: openocd-rtt, resource: probe, target: stm32h7x.cpu0, channel: 0 }
```

It searches the RAM in the board profile's `memory` for RTT's control block and finds it again
after a reset or a flash; `ram: { base: 0x24000000, size: 512K }` narrows the search. If OpenOCD runs on
another host, its `bindto` must let the RTT port (`rtt_port`, default 9090) through. It needs a chip
whose memory the probe can read while it runs, such as a Cortex-M; OpenOCD reads an ESP32-S3's only while
it is halted. Tried on an STM32H745 with Zephyr's shell:

- 20 KB/s arrived completely. Firmware that writes faster than the probe reads usually drops the rest.
- On a chip with a data cache (Cortex-M7) the firmware must set up RTT at every start
  (`CONFIG_SEGGER_RTT_INIT_MODE_ALWAYS=y`), or keep it in uncached memory. With Zephyr's default the console can
  stay silent after a reset.

The simulator also serves the dummy device API: REST on `$DUMMY_DEVICE_HTTP_PORT` and a
text-command test API on `$DUMMY_DEVICE_API_PTY`. Through MCP, `device_call` runs an
operation from the API profile on either interface (`via: rest` or `via: test_api`),
`device_events` reads what the device sends on its own, and `http_request`,
`iface_send` and `iface_receive` give raw access for exploring. Its PWM output, on logic
analyzer channel 0 (`PWM_OUT`), shows the mode: 10 % duty cycle when idle, 50 % in `measure`,
low in `sleep`. Its IAP endpoints (`/iap/prepare`, `/iap/upload`, `/iap/status`,
`/iap/apply`) are shaped like the CAN sniffer firmware's; `device_update` runs the phases the
target profile declares for them and `update_status` shows the device's update state. For probe tools without a
probe, `embeddedrig-dummy-device fake-tools --dir DIR` writes fake `probe-rs` and `openocd`
executables that flash the simulator. It also acts as a running OpenOCD: its Tcl port on
`$DUMMY_DEVICE_OPENOCD_PORT` (4556 by default) takes the commands the `openocd` backend sends
to an OpenOCD service, such as one that owns the probe on a lab host.

A device with MCUboot and Zephyr's MCUmgr on a serial port is updated by the `mcumgr` updater
(`pip install -e '.[mcumgr]'`, part of `dev`), without steps to declare:

```yaml
capabilities:
  update: { driver: mcumgr, interface: smp, image: signed_bin }   # zephyr.signed.bin
interfaces:
  smp: { transport: serial, resource: uart-smp, protocol: smp }
```

It boots the new image on trial and confirms it once the device answers with it. Firmware that
crashes or can't be reached is undone by MCUboot at the next reset, and the update says so. The
`smp` protocol also carries MCUmgr's other commands as device operations, e.g. an echo as
`{ group: 0, id: 0, op: write, data: { d: "{text}" }, result: $.r }`. Tried on an ESP32-S3 with its
shell and MCUmgr on one USB port; SMP over UDP or Bluetooth isn't there yet.

The first answer confirms the new image. Firmware that crashes only after that has been confirmed
already, and MCUboot keeps it. With `confirm_after: 10` it has to run for 10 seconds and still answer; if it
crashes before that, the old one comes back and the update fails. Each update then takes that much longer.
With `confirm: false` it stays on trial, and the next reset brings the old one back unless something confirms
it before.

A board with a single serial line has its console and its device interface on the same port: give both
the same `resource`, and the interface works through the console
([decision 0014](doc/design_decisions/0014-one-port-for-console-and-interface.md)):

```yaml
capabilities:
  console: { driver: serial-console, resource: uart }
interfaces:
  shell: { transport: serial, resource: uart, protocol: text-commands, echo: true, end: { prompt: "> " } }
```

If the firmware has an OpenAPI 3 description of its REST API, its operations are imported instead
of written by hand. The API profile names the document (YAML or JSON) and changes or adds what
the document can't know:

```yaml
# profiles/apis/my-device.yaml
api: my-device
provider: openapi
document: openapi/my-device.yaml     # relative to this file; not in apis/ itself
operations:
  startScan: { name: start_scan }    # rename
  reboot: { kind: command }          # a GET that acts: not repeated when its answer is lost
  get_version: { bindings: { test_api: { send: "version", parse: 'fw=(?P<firmware>\S+)' } } }
```

Path, query and header parameters and the fields of a JSON body become the operation's arguments,
the response schema checks the answers. Operations that need more than JSON (a file upload as a
form, plain text answers) are left out, and `target_list` says which. Tested on a description of
the dummy device's API, not yet on a real firmware's.

A Saleae logic analyzer (Logic 8, Logic Pro 8/16) is a bench resource with `backend: saleae`
and needs `pip install -e '.[saleae]'` (part of `dev`). The backend talks to a Logic 2
automation server: the Logic 2 app with automation enabled, or the headless
`logic_automation_server` in that package, which needs no GUI and suits a lab host. Its
simulated devices stand in for hardware, so the A/B test runs both analyzers without one.

Signals are named by the target's wiring (`PWM_OUT: { la: la.ch0 }`). `signal_capture` records
them and reports each one's levels, edges, frequency and duty cycle; the samples are a CSV file
in the state directory. `signal_measure` adds periods and pulse widths (count, min, max, mean),
edge counts and the time high and low; `quantities` picks some. `signal_decode` turns UART,
SPI, I2C and CAN traffic into frames with times, values keyed by signal name, `error` where a
frame is broken and `partial` where the capture cut it. A decoder maps a protocol's lines to
signals, plus options: `{"protocol": "spi", "clk": "SPI_SCK", "mosi": "SPI_MOSI", "cs":
"SPI_CS", "mode": 0}`, or on the command line `embeddedrig decode TARGET spi clk=SPI_SCK
mosi=SPI_MOSI cs=SPI_CS mode=0`. Both tools record like `signal_capture`, or work on an earlier
capture (`capture`: its `file`) and a window of it (`start_s`, `end_s`) without recording again.
Decoding runs in EmbeddedRig on the samples, so it is the same with every analyzer
([decision 0005](doc/design_decisions/0005-protocol-decoders-in-the-core.md)). The dummy
device's PWM in `measure` mode (1 kHz, 50 %) reads as 'U' after 'U' at 2000 baud.

Single pins, such as a boot pin or a button, are lines of a `gpio` resource. Any command line tool can drive them:

```yaml
# bench: {line} is the name in the wiring, {level} is 1 or 0; release and get are optional
pins: { type: gpio, backend: command, set: "relayctl {line} {level}", release: "relayctl {line} off", get: "relayctl {line}" }
# target
capabilities: { gpio: { resource: pins } }
wiring: { BOOT0: { gpio: pins.4 } }
states: { bootloader: [ { gpio.set: { signal: BOOT0, level: high } }, reset.hard ] }
```

`gpio_set` drives a signal `high` or `low` until it is released or the lease ends, or with `pulse_s` only for that
long; `gpio_get` reads it. On the command line the lease ends with the command, so press a button with
`embeddedrig gpio TARGET BUTTON low --pulse 0.1`. Experimental: no real adapter has been tried
([decision 0017](doc/design_decisions/0017-gpio-lines.md)).

A CAN bus is a bench resource with `backend: python-can` (`pip install 'embeddedrig[can]'`). `interface`,
`channel` and any further key are [python-can's](https://python-can.readthedocs.io/en/stable/interfaces.html):

```yaml
# bench
can0: { type: can_interface, backend: python-can, interface: socketcan, channel: can0 }
# target, under capabilities
can: { resource: can0 }
```

Frames are written as for `cansend`: `123#DEADBEEF`, `18DB33F1#0201` (29-bit identifier), `123#R` (remote),
`123##1AABB` (CAN FD with bit rate switch). The bus listens from the first operation to the end of the
lease, so `can_read` and `can_expect` see every frame
([decision 0011](doc/design_decisions/0011-can-bus.md)). Experimental: no real adapter has been tried.

```sh
embeddedrig can TARGET send 7DF#020902 --expect '7E8#10??4902*'       # ?: any digit, *: any further data
embeddedrig can TARGET send 100#01 101#02 --count 500 --interval 10   # one frame every 10 ms
embeddedrig can TARGET read --duration 2 --match 7E8
```

## What stays the same

From 1.0 on, these don't change within a major version ([decision 0016](doc/design_decisions/0016-what-1.0-freezes.md)):

- the keys of the profiles, the names of tools, commands and fixtures, and their arguments;
- a result's frame (`ok`, `summary`, `data`, `artifacts`, `warnings`, `error`) and the error codes. `data` can get
  new keys, but none goes away;
- for plugins: the interfaces in `bench/capabilities` and in each `base.py` below `device/`, the class attributes
  that describe an implementation (`PROVIDES`, `SETTINGS`, ...), the names of the entry points, and `core.results`,
  `core.errors` and `core.host`. Everything else inside the package can change.

This doesn't cover what is marked experimental under [Status](#status): there a minor version may change profile
keys, arguments and plugin interfaces. The changelog says so, and when a feature is no longer experimental.

Before 1.0 a minor version may change all of them; the [changelog](CHANGELOG.md) says so. Names that changed so far still
work until 1.0, with a warning.

In a profile, times are in seconds and have no unit in their name (`timeout: 5`); arguments of tools and fixtures
have it (`timeout_s`). `default` can't be the name of an interface: `interfaces.default` names the one that is used
without `via`.

## Connect an MCP client

`embeddedrig serve` is an MCP server on stdio and works with any MCP client. Most clients take a
configuration like this; where it lives and the exact keys depend on the client:

```json
{
  "mcpServers": {
    "embeddedrig": {
      "command": "/abs/path/to/EmbeddedRig/.venv/bin/embeddedrig",
      "args": ["serve"],
      "env": { "EMBEDDEDRIG_PROFILES": "/abs/path/to/EmbeddedRig/profiles" }
    }
  }
}
```

Besides the tools, the server offers resources for watching the bench without acting on it.
Reading them takes no lease and moves no cursor:

| Resource | Content |
|---|---|
| `embeddedrig://profiles` | Loaded profiles after validation and `${VAR}` expansion, source files, load problems |
| `embeddedrig://leases` | Holder of each target and bench resource, in this server or another process |
| `embeddedrig://journal{?since,limit,target}` | Operations by every process that shares the state directory |
| `embeddedrig://{target}/console{?since}` | Console output the server has buffered, without moving `console_read` |

## Control panel

`embeddedrig-panel` is a terminal UI for one server. It is an ordinary MCP client and imports
nothing from `embeddedrig`, so it can run on another machine than the server:

```sh
pip install -e '.[panel]'
embeddedrig serve --transport streamable-http          # on the lab host
embeddedrig-panel --url http://127.0.0.1:8000/mcp      # --profiles DIR for the file view
```

- **Config:** profile tree; each profile resolved (from the server) next to its YAML file.
- **Run:** every tool, with a form generated from its input schema, progress and the result.
  Tools marked `*` act on the bench and take the target's lease like any other client.
- **Console, Journal, Leases:** live views built on the resources above.

## License

[Apache-2.0](LICENSE).
