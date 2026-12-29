# Changelog

Versions follow [Semantic Versioning](https://semver.org). Before 1.0 a minor version may change
profiles and interfaces; this file says so.

## 0.3.0

- **The device API on the command line:** `embeddedrig call TARGET OPERATION name=value`, with `--via` for another
  interface and `--wait SECONDS` to repeat it until the device answers.
- **Boards that are off while nobody uses them:** `power` on a bench resource now also works for serial ports,
  probes and network endpoints, and can name several outlets
  ([decision 0015](doc/design_decisions/0015-everything-powered-on-demand.md)). A server that starts switches
  off what is on without a lease.
- `powered_on_demand` in a lease's information lists outlets with their resources, no longer resources with
  their outlet.
- **Pins:** `gpio_set` and `gpio_get` (`embeddedrig gpio`, and `gpio.set` as a step of a state) drive and read a
  boot pin, a button or a ready output by its signal name, also as a pulse. The adapter is any command line tool
  ([decision 0017](doc/design_decisions/0017-gpio-lines.md)). Not tried on real hardware yet.
- **Bench supplies:** a supply that speaks SCPI over the network is an outlet (`backend: scpi`), with the voltage and
  current limit from the bench profile. `power_measure` (`embeddedrig power TARGET measure`) reads voltage, current and
  power, over a time as mean, min and max ([decision 0018](doc/design_decisions/0018-bench-supply-as-outlet.md)). Tried
  with a simulated supply only.
- The `supply` capability and its `PowerSupply` interface are gone; nothing implemented them.
- `actions` in a target profile is gone: they were listed, but nothing could run one. Use a state or a bench suite.
- **New names in profiles**, before 1.0 freezes them ([decision 0016](doc/design_decisions/0016-what-1.0-freezes.md)):
  the driver `serial_console` is `serial-console`, `timeout_s` of a suite in `tests` is `timeout`, and `pulse_s` in the
  state step `gpio.set` is `pulse`. The old names work until 1.0, with a warning in `target_describe`.
- **New names of tools:** `device_interfaces` is `iface_list`, next to `iface_send` and `iface_receive`. The old name works
  until 1.0, with a warning.
- **Times have their unit in the name** in the MCP tools and the pytest plugin: `timeout_s` in `console_expect`,
  `can_expect`, `iface_receive`, `debug_wait`, `device_wait` and `target.call`, `interval_s` in `device_wait`, `off_time_s`
  in `power`. The old names work until 1.0, with a warning.
- **Firmware that crashes soon after an update is undone:** with `confirm_after: SECONDS` the `mcumgr` updater
  confirms a new image only if it still runs after that time. Off by default.
- **Typos in a profile are reported:** an unknown key in a bench or target profile, in `tests`, `gdb` or `safety`,
  and an unknown step of a state show up as a warning in `target_list` and `target_describe`. Before, they were
  ignored without a word. So are settings that a driver, transport, protocol or updater doesn't know. Plugins take part
  by declaring theirs as `SETTINGS` and `RESOURCE_SETTINGS`; `openocd`, `probe-rs`, `cli-tool` and `python-can` take any.
- **Fixed: a misspelt argument of an MCP tool was ignored.** `flash` with `slott` flashed the default slot. Now the call
  fails with `invalid_argument` and says what the argument is called.
- **Fixed: web pages could reach a server in a container.** With `--host 0.0.0.0` the server took requests to any host
  name, so a page that points its own name at `127.0.0.1` could send it commands. Now it takes only local names,
  the address of `--host` and names given with `--allowed-host`. A client that uses another name needs that option.
- **Fixed: an upload that never ended.** A device that keeps restarting loses what it received each time, and the
  `mcumgr` updater started over for ever. After the fourth loss it now fails and says so.
- **Fixed: the RTT console on a real chip.** The boot output after a power cycle is matched; input right after a flash
  or together with a restart is no longer refused; output up to 20 KB/s arrives completely, as OpenOCD empties the
  buffer every 10 ms instead of 100; and a search no longer blocks the probe for seconds.
- **Fixed: no flashing while a second core sleeps.** `deploy/openocd/bench.cfg` leaves a core out of the reset that
  the probe can't reach, such as an STM32H745's CM4 that the CM7 never woke.

What was never tried on hardware is marked as experimental in the [README](README.md#status).

Tried on real hardware, on a managed USB hub with a port for each device:

- An STM32 board with its probe and network adapter, an ESP32-S3 and a logic analyzer come on when they are used
  and go off when the lease ends; the ESP32-S3 also after its idle time.
- An ESP-01S on a programmer that holds GPIO0 low starts in its bootloader after power on: it needs a reset first,
  e.g. by a state.
- Updates through MCUmgr on an ESP32-S3 with Zephyr 4.5 and MCUboot, its shell on the same USB port: to another
  version and back, the same image again, and firmware that crashes at its start, which MCUboot undid. With
  `confirm_after` also firmware that crashes 2 s after its start.
- The RTT console on an STM32H745 with Zephyr's shell: commands, resets, restarts, power cycles, other firmware with
  RTT elsewhere in RAM, and 2000 lines in 2 s.

## 0.2.0

- **One serial port for the console and a device interface:** give both the same `resource`, and text
  commands or MCUmgr work next to the console, also after the port was away for a reset
  ([decision 0014](doc/design_decisions/0014-one-port-for-console-and-interface.md)). A `baud` at the
  interface that differs from the console's is now a configuration error.
- **Power cuts during an update:** `tests/hardware/test_update_power_cut.py` cuts a board's power during the
  upload and while its bootloader copies, and checks that it comes back and takes the next update. It needs
  `--run-hardware --run-power-cuts`.
- A roadmap to 1.0 in [PLAN.md](PLAN.md#roadmap-to-10).

Tried on real hardware:

- Text commands on the console's port: MicroPython's prompt on an ESP32-S3, across restarts, and a status
  command on an ESP8266. MCUmgr on the console's port was tried against a model only.
- Power cuts during an update: an STM32H745 with MCUboot (overwrite only) recovered from one during the
  upload and from two while MCUboot copied.

## 0.1.1

The first release. EmbeddedRig builds, flashes, runs and tests firmware on a board or in simulation, for
developers, AI agents (MCP) and CI (pytest, CLI) alike. Version 0.1.0 has a tag only: uploading its images
failed.

### What it does

- **Targets as YAML profiles:** bench, board, target and device API. Profiles can come from several
  folders. Leases let several people, agents and CI jobs share a bench.
- **Build, flash, reset, console:** probe-rs, OpenOCD, Renode, or any command line tool the profile
  describes; one image per core where a chip has several. The console survives that a chip's own USB port
  disappears with a reset. Tools can run on another host or in a container of their own, over SSH.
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
- ESP32-S3 on its own USB port: flash with `esptool` in a tool container, reset, console.

### Tried in simulation or against models only

probe-rs, the serial text API, CAN adapters, smart plugs, the RTT console, MCUmgr updates, OpenAPI import
of a real device's description, and the logic analyzer (against Saleae's simulated devices). Breakpoints
and stepping were tried on firmware in Renode.

### Known limits

- No oscilloscope yet, and no way to drive GPIO pins.
- The console and a text command interface can't share one serial port (0.2.0 can).
- The server has no login: publish it on localhost only and use an SSH tunnel.
- Runs on Linux and macOS. Real boards in containers need Linux.
- Images are for x86-64. They leave out what contains Saleae's software; build that part yourself.
