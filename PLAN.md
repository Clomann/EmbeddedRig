# EmbeddedRig – Plan

Generic MCP server for automating embedded integration tests (bare-metal / RTOS targets).
Modular and extensible: every tool-, vendor- or host-specific implementation sits behind a
generic interface and is created by a factory.

## Scope and context

- **Targets:** bare-metal and RTOS MCUs (e.g. STM32 via ST-Link).
- **Instruments:** Saleae logic analyzer, oscilloscope (SCPI), later PSU, DMM, power switching.
- **Device interfaces:** the DUT itself exposes interfaces. Today that is a **REST API** over the network, plus **text commands** over serial as the test API. Bluetooth LE, CAN, USB and binary protocols are possible later, so the layers stay open for extension. The interfaces are used for software update, control commands and status reads, and they are test objects in their own right.
- **Software update:** today **IAP** (in-application programming): the application receives the image through the REST API, writes it to flash itself and then activates it.
- **Lab:** a small lab with the hardware attached to the dev machine (macOS). Remote or shared use must remain possible without redesign.
- **Test framework:** none yet. This plan adopts **pytest** and ships its own plugin.

## Guiding principles

1. **MCP is a front end, not the product.** The core library is driven by three thin front ends: the MCP server, a pytest plugin and a CLI. Anything an agent does through MCP can be replayed as a deterministic test without an LLM.
2. **Interfaces first, implementations behind factories.** Front ends and tests only see capability interfaces. Concrete drivers are chosen by a factory from configuration, host platform and tool availability.
3. **Signals, not channels.** The agent and tests refer to `I2C_SCL` or `PWM_OUT`. A wiring map resolves these names to `saleae.ch2` or `scope.ch1`.
4. **Small, stable MCP tool surface.** Tools take a `target` parameter. Per-board tools are not generated; board-specific behaviour enters through *actions*, *states* and *device API operations* declared in config. Optional later: an opt-in flag that exposes selected operations as dedicated, namespaced MCP tools (`dummy_device__set_mode`) so the model sees their schema directly.
5. **Safe by default.** Destructive operations are opt-in per profile and need explicit confirmation.

## Architecture

```
 MCP server        pytest plugin        CLI                ← front ends
      └──────────────┬──────────────────┘
               ┌─────▼──────┐
               │    Core    │  Target, config loader, DriverFactory, leases,
               │            │  journal, result/error types, state machine
               └─────┬──────┘
          capability interfaces (ABCs)
   Flasher · Resetter · Debugger · Console · BuildSystem · TestRunner ·
   LogicAnalyzer · Oscilloscope · PowerSwitch · Gpio
               ┌─────┴───────────────────────────────┐
          Backends (one per physical tool / session)
   probe-rs · openocd · stm32cubeprog · jlink · pyserial · saleae-logic2 ·
   scpi(rigol|siglent|keysight…) · sigrok · cmake · command · mock · sim
               │
          Resources (physical things on the bench: probe S/N, USB serial,
                     instrument address, BLE adapter, CAN adapter)
```

The device's own interfaces are a second stack, with every layer behind its own factory:

```
   Device API        operations: commands, reads, events, update   ← declared per product
        │
   Protocol/codec    rest-json · text-commands          ← first
        │            framed-binary · protobuf · CBOR · MCUmgr/SMP ·
        │            GATT-struct · Modbus · custom plugin  ← later / plugins
        │
   Transport         http(s) · serial                    ← first
        │            ble-gatt · tcp/udp · can · usb · rtt  ← later / plugins
        │
   Resources         device network endpoint, uart-b, host BLE adapter, can0, …
```

The details are in the "Device interfaces" section below.

### Resources → Backends → Capabilities

- A **resource** is a physical thing described in the bench config, such as an ST-Link with a given serial number, a USB-UART identified by VID/PID/serial, a Saleae device, or a scope at `TCPIP::192.0.2.50::INSTR`.
- A **backend** owns the session to one resource or tool. One probe-rs session can provide *several* capabilities (Flasher, Resetter, Debugger, RTT Console). This matters because a probe can't be opened twice concurrently.
- A **capability** is a facet that a backend exposes, typed by its interface.

### Factory

```python
@register_backend(
    name="probe-rs",
    provides={"flash", "reset", "debug", "console.rtt"},
    hosts={"darwin", "linux", "win32"},
    requires_exe=["probe-rs"],
)
class ProbeRsBackend(Backend):
    Config = ProbeRsConfig                     # pydantic model, validated at load time

    @classmethod
    def check_available(cls, ctx: HostContext) -> Availability: ...
    def capability(self, kind: str) -> Capability: ...
```

`DriverFactory.create(kind, spec, ctx)`:
1. Candidate list = `spec.driver`, or for `driver: auto` the profile's `prefer:` list, or the backend the capability's bench resource names (e.g. an outlet's `backend: uhubctl`), or the built-in default order for that kind.
2. Filter by host OS, by the resource type the backend supports, and by `check_available` (executable present, device enumerated, app API reachable).
3. Reuse an existing backend session for the same resource if one exists. Otherwise instantiate one.
4. If no candidate is left, raise `NoDriverAvailable` with a reason per rejected candidate, so the agent can explain what's missing.

Plugins register through Python entry points (`embeddedrig.backends`). The built-ins use the same mechanism and are installed as extras: `pip install embeddedrig[stlink,saleae,scpi]`.

Instrument dialects follow the same pattern one level down. The `scpi` oscilloscope backend uses a sub-factory keyed by `model` (Rigol DS1000Z, Siglent SDS, Keysight…), with a generic SCPI fallback.

## Device interfaces

The DUT's own interfaces are kept separate from bench capabilities. The probe and the instruments
are how *we* reach the device. Device interfaces are what the *product* offers, and they are part
of what is being tested.

### Layers

| Layer | Responsibility | Factory selects by |
|---|---|---|
| **Transport** | Move bytes or messages: open/close, send/receive, connection state, reconnect | `transport:` + resource type + host OS |
| **Protocol / codec** | Framing, encoding, request/response correlation, async notifications | `protocol:` |
| **Device API** | Named, typed operations with JSON-schema arguments and results | `api:` provider (YAML declaration, protobuf, Python module) |

A transport is opened lazily and kept open for the lease. Reconnection (for example after a
reset or a BLE disconnect) belongs to the transport. The protocol is told about it so it can
discard pending requests.

### First implementations

**`http` transport + `rest-json` protocol**
- Transport: base URL, device address resolution (static IP, DHCP reservation or mDNS name),
  timeouts, retries for idempotent reads, optional auth (basic or token) and TLS (including
  self-signed device certificates). A health probe (`GET /api/health` or similar) tells
  "device reachable" apart from "operation failed".
- Protocol: maps an operation to method, path, query, JSON body template and status-code
  handling, and maps the response to the result through JSONPath selectors.
- If the firmware has (or can generate) an **OpenAPI** description, operations are generated
  from it instead of being written by hand.

**`serial` transport + `text-commands` protocol**
- The protocol is configurable rather than hard-coded:
  - line terminator
  - echo suppression
  - end of response (prompt, terminator line or quiet timeout)
  - an error pattern (e.g. `^ERR (?P<code>\d+)`)
- Responses are parsed by regex with named groups, as `key=value` pairs or as embedded JSON.
- Unsolicited lines that match an event pattern become events instead of responses.

Any other protocol is a class implementing the `Protocol` interface, registered under the
`embeddedrig.protocols` entry point. Neither the core nor the MCP layer changes.

### Operation kinds

- **command**: a control action with an optional result (`set_mode`, `start_measurement`, `reboot`).
- **read**: a status or property read (`get_status`, `get_version`, `read_sensor`). Reads are side-effect free, so they are safe to retry and to poll.
- **event**: an asynchronous notification (BLE notify, unsolicited frames, log records). Events go into a cursor-based buffer, like the console.
- **update**: a software-update workflow (see below).

The same logical operation can be bound to several interfaces, for example `get_version` over the
REST API **and** over the serial test API. Callers pick one with `via:`; without it, the profile's default is
used. Tests can be parameterized over all bindings, which lets them check that the interfaces
behave the same.

### Device API declaration (per product, reusable across boards)

```yaml
# profiles/apis/dummy-device.yaml
api: dummy-device
operations:
  get_version:
    kind: read
    result: { type: object, properties: { fw: { type: string }, hw: { type: integer } } }
    bindings:
      rest:     { method: GET, path: /api/version, result: { fw: $.firmware, hw: $.hw_rev } }
      test_api: { send: "version", parse: 'fw=(?P<fw>\S+) hw=(?P<hw>\d+)' }
  set_mode:
    kind: command
    args: { mode: { enum: [idle, measure, sleep] } }
    bindings:
      rest:     { method: PUT, path: /api/mode, body: { mode: "{mode}" }, ok_status: [200, 204] }
      test_api: { send: "mode {mode}", expect: '^OK' }
  get_status:
    kind: read
    result: { type: object }            # free-form; the full JSON is returned
    bindings:
      rest:     { method: GET, path: /api/status, result: $ }
      test_api: { send: "status", parse: key_value }
  measurement:
    kind: event
    bindings:
      test_api: { match: '^EVT meas t=(?P<temp>-?\d+) h=(?P<hum>\d+)' }
```

Protocols that are too complex for a declaration (custom binary formats, stateful handshakes,
authentication) are Python plugins registered under `embeddedrig.protocols`. Existing definitions
should be imported, not retyped: OpenAPI, `.proto` files, a GATT dump, a JSON schema.

### Software update

`Updater` is a capability with its own backends, separate from `Flasher`:

- **Flasher**: development programming through the debug probe. Used to get the target into a known state.
- **Updater**: the product's own update path, which is under test.

An update always runs through the same phases, and each phase reports progress:

```
prepare → upload → verify → activate → wait for reconnect → check version
```

What each phase *does* comes from the backend. The first backend is **`step-updater`**: a
declarative updater whose phases are device API operations or raw interface requests. It covers
the REST + IAP path without product-specific code. The dummy target declares the flow of the CAN
sniffer firmware (`/iap/*`), which the simulator imitates in simplified form:

```yaml
update:
  driver: step-updater
  interface: rest
  image: image_bin                                          # artifact used when none is given
  image_check:                                              # checked before sending
    - { offset: 0, hex: "3db8f396" }                        # e.g. MCUboot magic
    - { size: 393216, hint: "the padded image" }            # exact size, or multiple_of
  status: { method: GET, path: /iap/status, reason: $.error_reason }   # what update_status shows, and why an update failed
  phases:
    prepare:   { method: GET, path: /iap/prepare, expect: { $.ok: true }, reason: $.reason }
    upload:    { method: POST, path: /iap/upload, body: "{image}", timeout: 120,
                 progress: { poll: { method: GET, path: /iap/status },      # what the device has taken in
                             done: $.upload_received, total: $.upload_total } }
    verify:    { method: GET, path: /iap/status, until: { $.apply_ready: true },
                 fail_if: [ { $.upload_state: error }, { $.verify_state: error } ],
                 reason: $.error_reason, interval: 0.5, timeout: 60 }
    activate:  { method: GET, path: /iap/apply, expect: { $.ok: true }, reason: $.reason }
    reconnect: { op: get_version, down_first: true, interval: 1, timeout: 90 }
    check:     { op: get_version, version: $.fw }
```

Conditions map result paths to values (all must match; a list matches when any entry does), so
the profile needs no expression language. `reason` quotes the device's own explanation when a
phase fails. `down_first: true` makes the updater wait until the device has actually gone away
before it accepts the reconnect. Otherwise the old firmware could answer and pass as the new one.
A device may restart before its answer to `activate` is out: with `down_first`, a lost answer doesn't
fail the update, `reconnect` and `check` decide. A step that needs nothing from the answer (no
`expect`, `reason`, ...) takes any success status, whatever the body is.
`device_update` takes the expected version; `check` compares it with what the device runs.
Upload progress is what the device reports it has received, polled while the upload runs;
without such a counter it is the bytes sent, which run ahead by what the connection buffers.

More backends plug in behind the same factory: IAP over serial (YMODEM, as in ST's IAP
application notes), MCUmgr/SMP (MCUboot; built for a serial line: `mcumgr`), the STM32 ROM bootloader (`stm32flash`), vendor BLE
DFU, or custom Python plugins.

The update path lends itself to negative tests, which the journal can turn into regression tests:
- corrupted or truncated image
- image for the wrong board or hardware revision
- connection drop mid-upload
- `activate` without a verified image
- power loss during upload or activation (needs a power switch, M7)

## Dummy target (placeholder for everything target-specific)

Until a real board and firmware are chosen, **everything target-dependent is a dummy**. That
covers the board facts, REST endpoints, the IAP flow, text command conventions, wiring and
image format. Generic code (core, factories, transports, protocols, `step-updater`, MCP tools)
is real and is developed and tested against the dummy. A real target later only adds YAML
profiles (and plugins if needed); generic code doesn't change.

The dummy consists of:

| Part | What it does |
|---|---|
| `dummy` board/target/API profiles | `profiles/{benches,boards,targets,apis}/dummy*.yaml`. All example configs in this plan use them. |
| **Dummy device simulator** (`embeddedrig.simulators.dummy_device`) | One process that behaves like a DUT: a local HTTP server with the dummy REST API (`/api/version`, `/api/status`, `/api/mode`, `/api/health`) and IAP endpoints shaped like the CAN sniffer's (`/iap/{prepare,upload,status,apply}`). It checks size and CRC, simulates a reboot as a short outage, and reports the new version after activation. It also runs a text-command responder on a pseudo-terminal (pty) that pyserial opens like a real port, and emits periodic `EVT` lines. It stays as simple as the scenarios allow: faults come from outside (a bad image, a test proxy that cuts the connection), not from switches inside the simulator. |
| `dummy` backends | Flasher, Resetter, Console, Debugger, LogicAnalyzer and Oscilloscope that return plausible, deterministic data. They are wired to the simulator: "flash" sets its firmware version, "reset" restarts it. |
| `dummy` bench | Resources point at the simulator: `127.0.0.1:<port>` and the pty path. |
| **Dummy firmware** (planned, `simulators/dummy_firmware/`) | A small Zephyr app with the same dummy API (shell commands, REST, the update steps, one PWM output), run in Renode through the `renode` backend. It replaces the simulator and the `dummy` backends in stages, once it is fast enough on Linux and the Mac ([decision 0002](doc/design_decisions/0002-renode-virtual-bench.md)). CI builds it; tests use a pinned image. It stays as simple as the simulator: faults come from outside, through Renode's monitor. |

The `mock` implementations are a separate thing: in-process test doubles for unit tests. The
dummy is a running stand-in device for end-to-end use through MCP and pytest.

## Configuration (three layers)

The examples below show the structure. All target-specific values in them are **dummies**
(see above).

**Bench**: what's physically on the desk (`benches/home.yaml`):

```yaml
bench: home
resources:
  stlink-a: { type: debug_probe, vendor: stlink, serial: "<probe-serial>" }
  uart-a:   { type: serial_port, match: { vid: 0x0483, pid: 0x374b, serial: "<probe-serial>" } }
  uart-b:   { type: serial_port, match: { vid: 0x0403, pid: 0x6001, serial: "<uart-serial>" } }   # FTDI on test-API UART
  dut-net:  { type: network_endpoint, host: dummy-device.local, fallback_ip: 192.0.2.80 }   # mDNS name or IP
  saleae:   { type: logic_analyzer, backend: saleae-logic2, api_port: 10430 }
  scope:    { type: oscilloscope, backend: scpi, model: rigol-ds1054z, address: "TCPIP::192.0.2.50::INSTR" }
```

Serial ports are matched by USB IDs, not by `/dev/cu.*` path, because those paths change between replugs on macOS.

**Board**: reusable hardware facts (`boards/dummy-board.yaml`):

```yaml
board: dummy-board
mcu: { family: dummy-cortex-m, part: DUMMY0001 }          # dummy until a real board is chosen
memory: { flash: { base: 0x08000000, size: 2M }, ram: { base: 0x20000000, size: 192K } }
```

**Target**: project + board + bench + wiring (`targets/dummy-device.yaml`):

```yaml
target: dummy-device
board: dummy-board
bench: home
uses: { probe: stlink-a, uart: uart-a }
api: dummy-device                # device API declaration (see "Device interfaces")

capabilities:
  build:   { driver: cmake, preset: dummy,
             artifacts: { elf: build/app.elf, image: build/app.hex, image_bin: build/app.bin } }
  flash:   { driver: auto, prefer: [probe-rs, openocd, stm32cubeprog] }
  reset:   { via: flash }
  debug:   { driver: auto, prefer: [probe-rs, openocd] }
  console: { driver: serial, resource: uart, baud: 115200 }
  update:  { driver: step-updater, ... }   # full example under "Software update"

interfaces:                   # device interfaces: transport + protocol per binding name
  rest:     { transport: http, resource: dut-net, base: /, timeout: 3.0,
              auth: { type: token, env: DUMMY_DEVICE_TOKEN }, protocol: rest-json }
  test_api: { transport: serial, resource: uart-b, baud: 115200, protocol: text-commands,
              eol: "\r\n", echo: true, end: { prompt: '> ' }, error: '^ERR (?P<code>\d+)',
              timeout: 1.0 }
  default:  rest

wiring:                       # signal name → instrument channel(s)
  UART_TX: { la: saleae.ch0 }
  I2C_SCL: { la: saleae.ch2 }
  I2C_SDA: { la: saleae.ch3 }
  PWM_OUT: { la: saleae.ch4, scope: scope.ch1 }
  VDD_3V3: { scope: scope.ch2 }

states:                       # state machine for ensure_state
  app_shell:
    - flash.ensure_image      # flash only if image hash differs
    - reset.hard
    - console.expect: { pattern: '> ', timeout: 5 }

actions:
  set_pwm:
    description: Set PWM duty cycle via shell
    args: { duty: { type: integer, minimum: 0, maximum: 100 } }
    steps:
      - console.send: "pwm set {duty}\n"
      - console.expect: { pattern: "ok", timeout: 2 }

safety:
  allow: [flash.erase_all]    # opt-in for dangerous ops (option bytes, RDP, OTP stay forbidden)
```

## MCP tool surface

| Group | Tools |
|---|---|
| Discovery | `target_list`, `target_describe` (capabilities, chosen backends, actions, states, signals, lease holder, GDB address and ELF for an external debugger), `bench_status(bench or target?)` (which resources are connected or available) |
| Lifecycle | `target_acquire`, `target_release`, `ensure_state` |
| Build / flash | `build`, `flash(image?, erase?, verify, confirm?, wait_s?, slot?)`: the target runs the image afterwards; `slot` for a target with an image per core. `erase` (gated) |
| Control | `reset(hard\|soft\|halt, wait_s?)`, `power(on\|off\|cycle, wait_s?)` (when a PowerSwitch exists); `wait_s` waits until the device answers its interface's health request |
| Console | `console_send`, `console_read(since_cursor)`, `console_expect(pattern, timeout)`. A background reader keeps a ring buffer, so no output is lost between calls |
| CAN | `can_send(frames, count?, interval_ms?)`, `can_read(since_cursor, match?)`, `can_expect(frame, timeout)`; frames as text like `cansend`'s ([decision 0011](doc/design_decisions/0011-can-bus.md)) |
| Device API | `device_call(op, args, via?)` for commands and reads (arguments validated against the operation's schema; `target_describe` lists operations with their schemas). `device_wait(op, args, via?, timeout)` repeats one until the device answers (after a boot; also a state step, `device.wait`). `device_events(op?, since_cursor)` reads buffered notifications. `device_interfaces` shows connection state per interface |
| Update | `device_update(image, via?, confirm?)` runs the update steps with progress. `update_status` reports the running version and the update state the device reports (e.g. pending image, last error) |
| Raw access (exploration) | `http_request(iface, method, path, body?)`, `iface_send_raw(iface, hex\|text)`, `iface_receive(iface, timeout)`; later `ble_scan`, `ble_gatt_dump`. Used to discover undocumented behaviour; the findings then go into the API declaration. Writes through raw access are journaled like everything else |
| Debug | Through embedded-debugger-mcp as the debug backend ([decision 0006](doc/design_decisions/0006-embedded-debugger-mcp-as-the-debug-backend.md)): `debug_attach`, `debug_status`, `debug_halt`, `debug_resume`, `debug_step`, `debug_breakpoint(at, set\|clear\|list)`, `debug_wait`, `debug_registers`, `debug_read_memory`, `debug_fault`, `debug_call` (its other tools), `debug_detach`, and `debug_mode` to hand the GDB ports to another debugger |
| ELF (no hardware) | `elf_symbolize(addresses)`, `elf_size_report`, `fault_decode(text)` (a Cortex-M fault dump from a log); the ELF from a path or from the target |
| Signals | `signal_capture(signals, duration, trigger)` → per-signal levels, edges, frequency and duty cycle, with the samples as a CSV file. `signal_measure(signals, quantities, capture?)` → frequency, period, duty cycle, pulse widths, edges and levels on the LA, on a fresh capture or a recorded one; analog quantities (Vpp, Vrms, rise time, ripple) are to go to the scope. `signal_decode(decoders, capture?)` → UART/SPI/I2C/CAN frames with times and signal names, truncated, decoded in the core ([decision 0005](doc/design_decisions/0005-protocol-decoders-in-the-core.md)). `scope_screenshot` returns image content the model can look at |
| Tests | `test_run(suite, filter)` → structured results from JUnit |
| Extensibility | `action_run(name, args)` |
| Journal | `journal_export(target, since?, holder?)` → a pytest file that replays the operations |

**Result convention:** every tool returns `{ok, summary, data, artifacts[], warnings[]}`. Errors are typed (`TargetBusy`, `NoDriverAvailable`, `Timeout`, `ExpectMismatch` with log tail, `SafetyRefused`).

**Bulky data** (full logs, captures, waveforms, build output) goes into MCP resources such as `embeddedrig://dummy-device/console` or `embeddedrig://captures/<id>.csv`. The tool result only carries a summary.

**Observation resources** show the bench without acting on it (no lease, no cursor moves, not journaled): `embeddedrig://profiles` (resolved profiles with source files), `embeddedrig://leases`, `embeddedrig://journal{?since,limit,target}` and `embeddedrig://{target}/console{?since}`. Dashboards such as the control panel are built on them.

## Cross-cutting concerns

- **Leases:** each target and each resource can be acquired exclusively, with a timeout. Tools that mutate state require the lease. A single home lab can work with auto-acquire, but the mechanism should exist from day one.
- **Long operations:** builds, flashing and long captures report MCP progress notifications. Background-task support comes later.
- **Safety:** `dangerous` operations are refused unless the target profile allows them. They also need an explicit `confirm: true` argument (or MCP elicitation). Option bytes, readout protection and OTP are excluded by default.
- **Journal:** every call is recorded with its arguments, results, durations and artifact references. `journal_export` produces a pytest file that uses the plugin's fixtures. Recording is in place: top-level target operations go to `journal.jsonl` in the state directory, shared by every server, test run and CLI call. The journal keeps no result data, so the export checks that each step succeeds, or fails with the recorded code, again.
- **Transport:** stdio for local use. Streamable HTTP for later remote use: the server runs on the lab host next to the hardware.
- **Testing the tool itself:** the dummy device simulator is the regression bench. Tests are mostly end-to-end scenarios and A/B comparisons (two builds, two interfaces, before/after an update) through the MCP tools; unit tests only where logic is hard to reach end to end. `mock` backends, `pyvisa-sim` for SCPI, and Renode/QEMU `sim` backends later.

## Host notes (macOS)

- ST-Link: probe-rs and OpenOCD both work on macOS. STM32CubeProgrammer CLI works as a fallback.
- Saleae: the Logic 2 automation API (`logic2-automation`, gRPC), served by the Logic 2 app or by the headless `logic_automation_server` that ships with `logic2-automation` 2.4.51+. `check_available` probes that port. Exports are written by the server, so a remote server needs an `export_dir` both sides see at the same path.
- Scope: use SCPI over LAN (`pyvisa-py`). USBTMC on macOS needs libusb and is unreliable, so prefer LAN.
- Network DUT: resolve `.local` names with `zeroconf` (Bonjour works natively). Recent macOS versions ask for "Local Network" permission for the app that runs the server (terminal or VS Code); a missing grant looks like a timeout, so `bench_status` should report it as a separate cause.
- BLE (later): use `bleak` (CoreBluetooth). macOS doesn't expose peer MAC addresses, only per-host UUIDs, so match devices by advertised name, service UUID or manufacturer data, never by address. The terminal or app running the server needs the Bluetooth permission.
- CAN: `python-can` (extra `can`), built. On macOS, use gs_usb/candleLight or slcan adapters; SocketCAN is Linux-only.

## Repository layout

The folders mirror the architecture diagram ([doc/arch.md](doc/arch.md)): one folder per layer,
with interfaces at the top of each layer and implementations below them.

```
pyproject.toml                    # package, extras, entry points for built-in plugins
doc/                              # arch.md, images/architecture.drawio + .png
deploy/                           # a bench in containers: Compose files, container files, smoke test
src/embeddedrig/
  frontends/                      # ── Front ends (no logic of their own)
    mcp_server/                   #    server.py, tools/*.py, resources.py
    pytest_plugin/                #    plugin.py, fixtures.py
    cli/                          #    main.py
  core/                           # ── Core library
    target.py states.py actions.py safety.py leases.py sessions.py
    journal.py results.py errors.py host.py
    config/                       #    models.py (pydantic), loader.py
    factory/                      #    registry.py, factory.py, entrypoints.py
  bench/                          # ── Bench capabilities
    capabilities/                 #    interfaces: flash, reset, debug, console, build, logic, scope, power, gpio
    backends/                     #    one folder per tool: dummy/, command/, serial_console/,
                                  #    probe_rs/, openocd/, saleae/, scpi/{dialects/}, renode/ (planned)
  device/                         # ── Device interfaces
    api/                          #    operation model, binding resolver, providers/{yaml,openapi}
    protocols/                    #    base.py, rest_json/, text_commands/
    transports/                   #    base.py, http/, serial/
    updaters/                     #    base.py, step_updater/
  simulators/                     # ── Stand-in hardware
    dummy_device/                 #    REST + IAP server, pty text commands
    dummy_firmware/               #    planned: Zephyr app run in Renode, no Python
  testing/                        # in-process mocks of every interface (for unit tests and plugin authors)
src/embeddedrig_panel/               # control panel: a terminal UI that is only an MCP client of the server
profiles/                         # YAML profiles (data, not code)
  benches/ boards/ targets/ apis/ #    dummy-* first
tests/
  unit/                           # only logic that is hard to reach end to end
  integration/                    # main suite: E2E and A/B against the dummy simulator (CI)
  hardware/                       # real bench, marked and skipped by default
```

- **Bench backends are grouped by tool**, because one tool session (e.g. probe-rs) provides
  several capabilities. **Device layers are grouped by layer**, because transports, protocols and
  updaters are combined freely in YAML.
- The **`dummy` backends** are ordinary backends registered through the factory. The **dummy
  device simulator** stands in for hardware, so it lives under `simulators/`.
- **`testing/`** holds mocks (in-process doubles); **`simulators/`** holds running fakes.
- **`mcp_server`**, not `mcp`, so the package isn't confused with the MCP SDK's `mcp`.
- **Dependency rule:** imports only point downward, `frontends → core → bench / device`.
  Backends, transports, protocols and updaters may import `core.results`, `core.errors` and
  `core.host` (plain data types), nothing above that. CI checks this with `import-linter`.
- Built-in plugins register through entry points in `pyproject.toml`, the same way external
  plugin packages do.

## Milestones

| Phase | Scope | Exit criterion |
|---|---|---|
| **M0** | Core types, config loader (bench/board/target/api), factories and registries (backends, transports, protocols, API providers), mock implementations of each, dummy profiles, MCP server with `target_list`, `target_describe` and `bench_status`, result/error conventions | MCP client can inspect the dummy target, including its device API; factory explains rejected drivers |
| **M1** | Dummy device simulator (pty console part) and dummy backends; `command` build; serial console with expect; `ensure_state`; leases. probe-rs and OpenOCD backends implemented against the generic interfaces and tested with stubbed executables | Agent can "build", flash, reset and assert on the boot log of the dummy target |
| **M2** | Simulator REST part. Device API: `http` transport + `rest-json`, `serial` transport + `text-commands`, YAML API provider (OpenAPI import if available), `device_call`, `device_events`, `http_request` and raw serial tools | Agent can read status and send commands to the dummy device over REST and over serial, with schema validation, and compare the two |
| **M3** | Simulator IAP endpoints (shaped like the sniffer's). `Updater` interface, `step-updater` backend, reconnect handling, version check, progress reporting | Agent can update the dummy device over REST, confirm the new version, and run negative tests (corrupt image, dropped connection, refused update) |
| **M4** | Saleae backend, SCPI scope backend (generic + one dialect), wiring map, `signal_capture`, `signal_measure`, `scope_screenshot` | Agent can check that a `set_mode` command shows up on a signal (PWM frequency/duty, I2C traffic) |
| **M5** | pytest plugin, journal, `journal_export`, `test_run` with JUnit; tests parameterized over interface bindings | An agent session becomes a CI-runnable test |
| **M6** | Debug (probe-rs / GDB-MI), RTT console and RTT transport, ELF tools, Cortex-M fault decoding. No debug tools of our own ([decision 0003](doc/design_decisions/0003-embedded-debugger-mcp-for-debugging.md)): they come from a debugger MCP server such as embedded-debugger-mcp, and M6 keeps: `embeddedrig hold TARGET -- COMMAND`, GDB address and ELF in `target_describe`, the RTT console through OpenOCD's RTT server (`socket://`), ELF tools that need no target. Since [decision 0006](doc/design_decisions/0006-embedded-debugger-mcp-as-the-debug-backend.md) the debugger is also the backend of the debug capability: debug operations in the core for all front ends, with a mode switch that hands the GDB port to another debugger | Agent can diagnose a HardFault to a source line |
| **M7** | PSU/DMM/power switch (enables power-fail update tests), safety gating with elicitation, BLE/CAN/USB transports, more updater backends, MCP over HTTP for remote use | Full bench automation, remote-capable |
| **M8** | Virtual bench ([decision 0002](doc/design_decisions/0002-renode-virtual-bench.md)), in stages: (1) serial ports open URLs (`socket://host:port`), `renode` backend (flash, reset, power, debug, console over Renode's monitor), `renode` test marker, checked against Zephyr's public `shell_module`; (2) Zephyr dummy firmware with REST and the update, in Renode on Linux and the Mac; (3) integration scenarios move to it, the Python simulator and `dummy` backends go | The integration suite runs against the dummy firmware in Renode, through the real backends and transports |
| **M9** | labgrid as a library for bench drivers ([decision 0008](doc/design_decisions/0008-labgrid-for-bench-drivers.md)), one backend at a time next to the old one: (0) a test that a crashed process frees its lease, a smoke test on the real board, one command for the fast gate; (1) `labgrid` backend with the serial console, then go or stop; (2) power; (3) OpenOCD and (4) Saleae as labgrid drivers of ours, if upstream wants them; (5) CAN (without labgrid), scope | Every scenario passes through labgrid's drivers on the simulator, in Renode and on the real board, and the replaced backends are gone |

### Status

- **M0** done: `15c045d`..`b9453ec`.
- **M1** done: simulator console and probe port `4ea6b1c`, dummy backend on the simulator
  `d3f1afe`, `command` build `cad6a65`, serial console `6176124`, leases `109a396`,
  build/flash/reset/console tools `76af591`, `ensure_state` `7600250`, fake probe tools
  `7aabc75` `ef8360e`, probe-rs and OpenOCD backends `eb113fc`. Follow-ups: CLI target commands
  `8b8adfa`, MCP progress `3a6eefc`, idle lease release `c672225`.
- **M2** done: simulator REST API and test API `46b8ba1`, `device_call` over REST with schema
  checks plus `device_interfaces` and `http_request` `607a333`, serial `text-commands` with
  events, `device_events`, `iface_send`/`iface_receive` and the REST/serial A/B test `c86eff4`.
  OpenAPI import (`provider: openapi`): an API profile names the document and adds or changes
  operations; checked on a description of the dummy device's API. Open: a real device's document.
- **M3** done: sniffer-shaped IAP endpoints in the simulator `b3fca48`, `step-updater` with
  `device_update` and `update_status` `c98765f`, upload progress from the device's count.
  The first real target, the CAN sniffer on a NUCLEO-H745ZI-Q, is profiled outside
  this repo, next to its bench. Tried on the board (2026-12-26): each core flashed at its own
  address, a reset, a power cycle and the encrypted update over REST, each waiting until the
  device answers; the wrong update image is refused before the upload.
  `mcumgr` updater for MCUboot devices, on the `smp` protocol over a serial line, tested against
  a model of a Zephyr board and on an ESP32-S3 with Zephyr (2026-12-29). Open: SMP over UDP and BLE.
- **M4** in progress: `signal_capture` over the wiring map `e4dba2e`, simulator PWM output
  that follows the device mode `3e7f6ba`, Saleae backend (Logic 2 automation API, headless
  server) with the dummy/Saleae A/B test `a33af74`. `signal_measure` on fresh and recorded
  captures `39a712f`; `signal_decode` with decoders in the core (decision 0005) for UART and SPI
  `7946485`, I2C `1e6ede6`, CAN `dbd03a9`. Open: SCPI scope, `scope_screenshot`, analog
  quantities in `signal_measure` (from the scope), decoding real traffic on the bench (needs its
  wiring in the target profile).
- **M5** done: pytest plugin with the `target` fixture and an example bench suite for the
  dummy device `c7149bb`, `test_run` (MCP) and `embeddedrig test` (CLI) on a target profile's
  `tests` suites `89f6b97`; updates check the version the image names (`image_version`)
  `8c961d6`. The CAN sniffer's bench suite lives in its firmware repo (`tests/bench`); it ran
  against a fake of its API, not yet on hardware. `journal_export` (MCP) and `embeddedrig
  journal-export` (CLI) turn the journaled operations into a pytest replay `de3b8b2`. A test
  that takes the `via` fixture runs once per device interface `77ce83b`. M5 is done.
- **M6** started: `embeddedrig hold` keeps a target's lease while another tool runs, e.g. a
  debugger's MCP server (decision 0003) `b0eebb1`; `target_describe` reports the GDB server's
  address and the ELF from the profile's `gdb` block (Renode's GDB server for the shell
  target) `835bc9c`, one server per core for a target with several `d2c607d`. The debugger
  is embedded-debugger-mcp with a plain-GDB backend of ours, in the user's fork, a submodule
  in `third_party/` `0f064f2`; the bench host's image includes it. Checked on
  Renode, QEMU and both cores of the real board
  (decision 0003); upstream PRs drafted. ELF tools that need no target, through pyelftools
  (extra `elf`), checked against binutils on the dummy firmware's release: `elf_symbolize`
  `e044b10`, `elf_size_report` per memory region `b20d737`, `fault_decode` for Cortex-M dumps
  (Zephyr's, register lines), which takes a HardFault from a log to a source line `b81277d`.
  Decision 0006, step 1 done: embedded-debugger-mcp is the backend of the debug capability.
  The session-based `Debugger` `3aa2bd1`; the backend (the binary as a child MCP server per
  session, its tools and result texts in one place, a fake for tests), debug sessions under
  the lease that refuse flash, reset and power, `debug_call` for its other tools, the mode
  switch and the MCP tools `824e0a7`; `target.debug()` and the journal export `67514c8`;
  `embeddedrig debug` and `debug-mode` `550fd51`; the Renode targets, checked with the real binary
  on the dummy firmware `cbf2461`. Step 2 done: `debug_step` `976cf7f`; `debug_breakpoint` at
  addresses or symbols of the ELF, and `debug_wait` for the hit `7282a63`; on the firmware in
  Renode, a REST request stops at a breakpoint on its handler `39e1370`.
  On the CAN sniffer's board (2026-12-26), attach, status, registers, a memory read and detach
  passed on both cores. RTT console through OpenOCD (`openocd-rtt`), tested against a model of
  OpenOCD's RTT. Open: the RTT console on a board; RTT as a transport for device APIs.
- **M7** started: erasing the whole flash needs the target profile's `safety.allow` and a
  confirmation (`confirm` in MCP, where the `flash` tool asks the user through elicitation;
  `--yes` in the CLI) `cbb51a0`. Power switches (decision 0004 `7d0baf6`): a target's outlet is
  a bench resource (`power_switch`) with its own lease, switched by `power` (MCP), `embeddedrig
  power` (CLI) and `target.power` `2d26023` `c3aac53`; what loses power with it (`powers`, e.g.
  a probe and a USB-UART on one cable) is closed before the cut and waited for after it
  `5906ac8`. Backends: `command`, `uhubctl` for a managed USB hub's port (tested against a fake
  uhubctl) `0634848`, `renode` (pauses; boots with the RAM cleared) `03314a6`. A real hub: a free
  port switched by `embeddedrig power` (uhubctl in a container on the Linux bench); the CAN
  sniffer's cut on the ST-LINK's port, which supplies the board, boots it afresh, but the kernel
  powers the port back on within 1.5 s (decision 0004). Instruments powered on demand (decision
  0007): an instrument with `power` is switched on at its outlet when a target uses it, and off
  after `idle_off` or when the lease ends `03a2b4b`; bench status tells an instrument that is
  off from one that is missing, and whether the Saleae itself is connected, not only Logic 2
  `8f4c2b7`. A longer cut on the real hub: uhubctl runs on the host with sysfs,
  reached through the outlet's `exe` `a74d366`
  `9523f29`; tried for 8.6 and 21 s. During a cut OpenOCD still answers, so bench status asks it
  to poll the target `8ed947e`. Open: a target that captures
  with the Saleae (after its rewiring); smart plugs.
- **M8** stage 1 done: serial ports and the serial transport open URLs such as
  `socket://host:port` `35a371f` (checked in `bench_status` `3300b56`); `renode` backend (flash,
  reset over Renode's monitor) with the `zephyr-shell-renode` target and the `renode` test marker
  `18dffee`. Checked against Renode 1.16.1 on the lab server: 14 s from a fresh Renode, 2.4 s
  once its machine exists. The first flash on a fresh Renode keeps its boot output `cbab76e`.
  On the bench Renode runs as a service, with simulated Ethernet through a TAP device and
  port forwards (spike in decision 0002 `46771dc`).
- **M8** stage 2 in progress: the dummy firmware has its own repo
  (EmbeddedMCP-Renode-Dummy-Firmware) and reaches EmbeddedRig as pinned releases. Step 1, the
  UARTs: target `dummy-firmware-renode` (machine from the profile's setup alone) and the A/B
  test against the Python simulator, `test_dummy_firmware.py` `05c817b`, on a local build
  until the first release. Step 2, REST over Ethernet: interface `rest` through Renode's TAP
  and a port forward, A/B test over REST too `4dc7089`. The A/B test runs on the pinned release
  `d0ae504`, and the profile builds the machine from the same release's Renode script (v0.1.1)
  `98e4e46`. Step 3, the update with MCUboot: the `renode` backend also flashes HEX images
  (MCUboot and the application), kept across resets like a real flash; the target updates over
  REST like the simulator, and `test_dummy_firmware.py` runs the update scenario on both targets
  (a corrupted image, a refusal while measuring, A to B, B after a reset). The tests run on the
  pinned release v0.3.0 (HEX image, Renode script and signed image); its update keeps the
  version, and `DUMMY_FIRMWARE_UPDATE` names another build's image for A to B. Power cuts
  during the update (decision 0002 `1f412c8`): cut during the upload, the old version boots with
  a clean update state `771b139`; cut while MCUboot copies, the next boot copies again and the
  new version comes up `bde1aa8`. Stage 3 gate measured on the Mac and the Linux bench (decision
  0002 `2d1883d`): boots, resets and REST calls are fast enough (under 1 s, 10–34 ms), updates are
  not (7–15 s against 0.5 s); moving every scenario would take the suite from about 2 to 4–9
  minutes. Since then (decision 0002): one monitor connection per Renode, a describe in 2 ms
  instead of 1 s on Linux `a6d49d3`; `matches` and `erase` in the `renode` backend `cfd6058`; the
  updater sees a restart quicker than its poll, so an image MCUboot rejects fails in seconds, not
  120 s `e630a83`, with a warning when an update can't be told from a rejected image `41adc0f`; a
  power cut on one target in a shared Renode leaves the others running `ec16c45`; the first REST
  request waits until the firmware's HTTP server answers `8c04165`, through `device_wait`
  `3d3859b`. The decision is open; before it: a B release. On the way: the simulator stops 1.5 s
  faster per test `73b3eec`, a lease read in `describe_target` that lost the race against an idle
  release on Linux `90d1d1f`.
- **M9** in progress (results in decision 0008). Step 0: a killed lease holder `25460c6`, fast gate and
  smoke test for real boards `c1ae46b` (run on the simulator and in Renode, not on a real board yet).
  Step 1: the console on labgrid's serial driver `72e37d9`. Step 2: smart plugs and network power
  strips through labgrid `b92f218`; no real plug tried. Step 5: CAN as our own backend on python-can
  `170a19d` (decision 0011); no real adapter tried. Open: whether steps 3 and 4 (OpenOCD and Saleae as
  labgrid drivers) are worth it; the recommendation is only if labgrid wants them.
- Beyond the milestones: shared operation journal `27c196b` (export in M5),
  observation resources for profiles, leases, journal and console `762b97d`, `serve` on a
  chosen HTTP host and port `c734952`, control panel `embeddedrig-panel` `bcc9a89`.
- From tests on a real dual-core STM32H7 board. Updates over REST: a broken connection isn't an
  unreachable device `318ee24`, an upload answered with a web page `548fb5b`, a restart before the
  answer to `activate` `aebec7d`, the device's reason for a failure `32dcc4e`, the image's size
  `d09c86f`. Flashing: OpenOCD's missing flash bank `13b73c1`, the target runs afterwards `e2223ec`,
  an image per core `47325d2`, a rejected debugger no longer blocks the probe `32d5755`. Waiting for
  the device without a console `6c85ad5`, no power on that can't be confirmed `9f0625f`, bench
  status of a target `6afe871`. Open: the same on the board, once deployed.
- Running it: profiles from several folders `0c38d21`, and a bench in containers in `deploy/`, which
  starts without hardware and which CI tries out
  ([decision 0012](doc/design_decisions/0012-deployment-in-this-repo.md)). A board's own tools run in
  containers next to it, over SSH ([decision 0013](doc/design_decisions/0013-tool-hosts.md)); tried
  with an ESP8266 on the Linux bench. Package and images
  are published with each release (`.github/workflows/release.yml`), from 0.1.1 on.

The order of M2–M6 is open; it follows what you need first. A real target can be added after any
milestone: write its profiles (bench resources, board, API bindings, `step-updater` phases) and
run the same tools and tests against it.

## Roadmap to 1.0

The milestones say what EmbeddedRig can do; the versions say when it is ready to rely on. Up to 1.0,
trying what exists on real hardware comes before new features.

| Version | Goal | What goes in |
|---|---|---|
| **0.2** | More boards on one bench | Console and device interface on one serial port ([decision 0014](doc/design_decisions/0014-one-port-for-console-and-interface.md)); two ESP boards on a bench for good; a power cut during an update on a real board (`tests/hardware/test_update_power_cut.py`) |
| **0.3** | Instruments on real signals | Boards and instruments that are off while nobody uses them ([decision 0015](doc/design_decisions/0015-everything-powered-on-demand.md)); CAN with a real adapter, the Saleae on a board's signals, the RTT console and MCUmgr updates on a board |
| **0.4** | New instruments | Oscilloscope and multimeter (SCPI); bench supply ([decision 0018](doc/design_decisions/0018-bench-supply-as-outlet.md), built, not tried on hardware); driving GPIO pins ([decision 0017](doc/design_decisions/0017-gpio-lines.md), built, not tried on hardware) |
| **1.0** | Stable | Profile format and tool names don't change any more within a major version; what to settle before is in [decision 0016](doc/design_decisions/0016-what-1.0-freezes.md) (proposed); a decision on a login for the server; every listed feature tried on real hardware or marked experimental |

Later, when somebody needs it: Bluetooth, MCUmgr over UDP or Bluetooth, CAN signal names (DBC) and
diagnostics (UDS).

## Open decisions

- probe-rs vs OpenOCD as the default for `driver: auto` on STM32. Proposal: probe-rs (simpler, Rust-native RTT), OpenOCD as fallback.
- Which oscilloscope model to target first (determines the first SCPI dialect). There is no
  scope on the bench yet, so the SCPI backend and `scope_screenshot` wait.
- Renode as a virtual bench for the real firmware, and with a Zephyr dummy firmware as
  EmbeddedRig's own regression bench (M8,
  [decision 0002](doc/design_decisions/0002-renode-virtual-bench.md), still proposed): stages 1
  and 2 are built; whether the integration scenarios move to it (stage 3) is open, see M8.

Settled: labgrid becomes a library for bench drivers, under our own capability interfaces, leases and
profiles ([decision 0008](doc/design_decisions/0008-labgrid-for-bench-drivers.md)). Jumpstarter is
postponed until boards are shared or a project needs automotive diagnostics
([decision 0009](doc/design_decisions/0009-jumpstarter-postponed.md)); LAVA isn't adopted
([decision 0010](doc/design_decisions/0010-lava-not-adopted.md)). Power cuts come first from
Renode (the simulated board is switched off during an update, and MCUboot has to recover), later
from a managed USB hub on the real bench; both behind the same PowerSwitch capability. No debug
tools of our own: live debugging is embedded-debugger-mcp's (decision 0003), which EmbeddedRig
calls as the backend of its debug capability, so every debug call goes through the layers
(decision 0006); what needs only the ELF stays ours (`elf_symbolize`, `elf_size_report`,
`fault_decode`).

## Deferred until a real target exists (dummies until then)

- Board and MCU, and the probe target name.
- Device REST API: endpoints and payloads, auth, and whether an OpenAPI description exists or can be generated.
- How the device is addressed on the network: static IP, DHCP reservation or mDNS.
- IAP details: image format (raw `.bin`, header/CRC, signature), single or chunked upload, activation (bootloader copy, dual bank, jump), rollback.
- Text command conventions on the serial test API: prompt, terminators, error format.
- Wiring of signals to logic analyzer and scope channels.
