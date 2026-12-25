# 0008: Use labgrid as a library for bench drivers

- Status: accepted, not built yet
- Date: 2026-12-25
- Replaces the part of [decision 0001](0001-no-jumpstarter-for-now.md) that ruled out labgrid.
  Jumpstarter and LAVA have their own records: [0009](0009-jumpstarter-postponed.md),
  [0010](0010-lava-not-adopted.md).

## Context

Decision 0001 kept a bench layer of our own and set labgrid aside as "built around embedded Linux
boards". We looked again, for two reasons:

- We want to build on mature open-source projects where they fit, and give our improvements back
  to them, rather than maintain everything alone.
- The bench needs more kinds of instruments: a smart plug, an oscilloscope, CAN. Each is a driver
  that others may already have written.

[labgrid](https://github.com/labgrid-project/labgrid) (LGPL-2.1+, version 26.1) has been developed
since December 2016. In the last 12 months it had 66 contributors and 758 commits. It isn't limited
to Linux boards: serial ports, power switches, OpenOCD, sigrok and VISA instruments work the same
way for a microcontroller.

What we know comes from its source, its documentation and a dry run of the installation next to
our dependencies. **We haven't run labgrid on this bench yet**; step 1 below does that.

### What labgrid covers of our bench

| Need | labgrid 26.1 | Result |
|---|---|---|
| Serial console | `RawSerialPort` (a port path), `NetworkSerialPort` with `protocol: raw` (a socket, as Renode's UARTs) | use it |
| Power through a command | `ExternalPowerDriver`: commands for on, off and cycle. It can't read the outlet's state. | use it, keep our state readout |
| USB hub port | `USBPowerDriver` calls `uhubctl` with fixed options and finds the hub through udev. A wrapper that accepts only a few options refuses them. | use `ExternalPowerDriver` with the wrapper instead |
| Smart plug, network power switch | `NetworkPowerDriver` with about 30 device types, among them Shelly, Tapo and TP-Link, but not Philips Hue | use it when we get one of these; a Hue plug through a command |
| Oscilloscope | `PyVISADriver` opens the instrument; the commands per model stay ours | use it for the planned scope |
| OpenOCD | `OpenOCDDriver` starts an OpenOCD per operation, with its GDB, telnet and Tcl ports off. It can't use one that is already running. | our driver, offered upstream |
| Logic analyzer | sigrok, not Saleae's Logic 2 | our driver, offered upstream |
| CAN | nothing | new driver on python-can, offered upstream |
| Debugger, Renode, build | nothing | stays ours |
| Device API, updates, measurements | nothing | stays ours |

## Decision

**labgrid becomes a library inside our process.** A new `labgrid` backend builds labgrid's
resources and drivers from the bench profile and offers them through our capability interfaces.

![Target architecture with labgrid](../images/architecture-labgrid.png)

Source: [architecture-labgrid.drawio](../images/architecture-labgrid.drawio). The
[current architecture](../arch.md) stays the reference until the migration is done.

**What moves to labgrid**

- The serial console and the power switches use labgrid's drivers.
- The planned oscilloscope and smart plug use labgrid's drivers from the start.
- OpenOCD (a running server) and Saleae Logic 2 become labgrid drivers that we write from our
  existing backends. CAN is a new one. All three live here first and are offered upstream.

**What stays ours**

- The capability interfaces: they are the contract between the core and any backend, and what
  lets us run the old and the new backend side by side.
- The core: targets and states, leases, journal, safety gating, results, signals, ELF tools.
- The MCP server, the pytest plugin and the CLI.
- The device interfaces and the updaters.
- The backends for Renode, the build and the debugger. embedded-debugger-mcp stays the debugger
  (decision 0006).

**The profiles stay the only configuration.** No labgrid environment file is written by hand; the
backend builds the labgrid objects from our YAML.

**No coordinator, exporter or SSH for now.** labgrid needs them when boards hang off several hosts
or several people share them. EmbeddedRig runs on the bench host and reaches everything directly.

## Constraints found in labgrid's source

They shape the design above, and step 1 has to prove that each is solved.

1. **labgrid's locks can't replace our leases.** Its coordinator records which user on which host
   acquired a place, not which process. If that process dies, the place stays acquired. Our leases
   belong to a process, and the operating system frees them when it dies. So leases stay. If a
   coordinator comes later, taking a lease also acquires the place.
2. **labgrid isn't meant for several threads,** as its developer guide says. Our MCP server runs
   operations in worker threads, and a console reads in the background. Each labgrid target
   therefore gets one owner: a single thread or a lock that every call goes through.
3. **Both pytest plugins define a `target` fixture.** labgrid registers its plugin as soon as it is
   installed. Ours has to switch it off, so that a project's bench suite keeps getting our `target`.
4. **labgrid-mcp isn't usable next to our server.** It needs MCP SDK 1.x, ours needs 2.x. It also
   needs a coordinator and can't flash through OpenOCD.
5. **labgrid adds dependencies,** 12 packages in the dry run, among them gRPC reflection, pyudev and
   pyusb. It stays an optional extra until the old backends are gone.

labgrid's license (LGPL-2.1+) allows use as a dependency of our Apache-2.0 code. Drivers copied from
labgrid's own code would be LGPL; we call them and don't copy them.

## Options we didn't take

- **Keep the bench layer entirely ours** (decision 0001). It works today and costs no migration.
  But each new instrument is ours to write and maintain, and none of it helps anyone else.
- **Rebuild on labgrid:** its environment files, coordinator, strategies and pytest plugin instead
  of ours. We would lose the leases that a crash frees, the profiles and the MCP tools, or have to
  rebuild them on top.
- **Use only labgrid's command line** from the `command` backend. That needs a coordinator and an
  exporter even on one host, and returns text to parse.

## Reasons

- **New instruments get cheaper.** The smart plug and the connection to the scope come with
  labgrid. That is where most of the benefit is.
- **Our drivers become useful to others.** A driver for a running OpenOCD answers a wish that has
  been open in labgrid for years (issue #1016 is related). As far as we found, labgrid has nothing
  for Saleae Logic 2 or CAN.
- **labgrid accepts outside work.** Of its last 38 closed pull requests from outside, 21 were
  merged, after 10 days in the median.
- **The risk is small.** The capability interfaces allow moving one backend at a time, with the old
  one next to it for comparison.

What it does **not** bring is much less code today. The backends labgrid's own drivers replace are
small: the serial console (142 lines) and the hub switch (141), plus the power part of `command`.
OpenOCD (231) and Saleae (263) are rewritten, not dropped, and the adapter is new.

## Migration

One backend at a time. In each step the new backend is chosen in the profile, the same scenarios
run on the old and the new one, and the old one is deleted only after the step has passed.

| Step | What | Done when |
|---|---|---|
| **0. Safety net** | Two missing tests (below); one command that runs the fast gate | The gate passes on today's code |
| **1. Console** | The `labgrid` backend with the serial console; constraints 2, 3 and 5 solved | Console scenarios pass on a pty, on a socket and on Renode, with no output lost |
| **2. Power** | Power through `ExternalPowerDriver` | Power scenarios pass; a real cut on the hub |
| **3. OpenOCD** | Our driver for a running OpenOCD; discussed upstream first | Flash scenarios pass; the real board is flashed through it |
| **4. Saleae** | Our driver for Logic 2 | The A/B test of dummy and Saleae passes; a real capture |
| **5. New drivers** | CAN; scope and smart plug once they are on the bench | A scenario per driver |

After step 1 we decide whether to go on (see [Stop or revisit when](#stop-or-revisit-when)).

### Catching regressions

**Fast gate, after every change.** The scenarios that go through the bench layer, in four parallel
processes. On today's code: 39 tests in 42 s, against about 3 minutes for the whole suite.

| Group | Test files in `tests/integration/` |
|---|---|
| Debug | `test_debug` |
| Front ends, console | `test_cli_flow`, `test_pytest_plugin`, `test_console`, `test_serial_url` |
| Power, safety | `test_uhubctl`, `test_power`, `test_power_on_demand`, `test_safety` |
| Flash, leases, capture | `test_ensure_state`, `test_build_flash_console`, `test_flashers`, `test_leases`, `test_lease_idle`, `test_hold`, `test_logic_analyzers` |

These tests call the MCP tools or `Lab`, not the backends, so they stay the same while the code
below them changes. Unit tests of the factory and the mocks don't serve as a gate, because they
change with the design.

**Before each commit:** the whole suite, `lint-imports` and `ruff`, as always.

**Before an old backend is deleted:** also the Renode tests (`--run-renode`) and the smoke test on
the real board.

**Two tests are missing and come first:**

- **A lease after a crash:** kill a process that holds a target; the next one gets it at once. This
  is the property labgrid's locks don't have, and no test covers it.
- **A smoke test on the real board** in `tests/hardware/`, which is empty: flash, read the console,
  call the device API, cut the power. Fakes can't show what a new driver does to real hardware.

### Working with upstream

- Ask in an issue before writing a bigger driver, as labgrid's contribution guide wants.
- A pull request needs documentation, tests and a `Signed-off-by` line.
- We don't wait for a merge. A driver lives in this repo as a labgrid plugin until a labgrid release
  has it.

## Consequences

- A bug in a driver may now need a fix in labgrid. We pin the version and update on purpose.
- Errors from labgrid are translated to our error codes in one place, the `labgrid` backend.
- Only the `labgrid` backend imports labgrid. The core and the front ends never do; a rule
  for `lint-imports` comes with step 1.
- Decision 0004 (one resource per outlet) and decision 0007 (instruments on demand) stay as they
  are. Only the backends that switch change.
- For a while two backends exist for the same instrument.

## Stop or revisit when

- **After step 1**, if the console loses output, if threads need workarounds in labgrid itself, or
  if the adapter grows larger than the backends it is meant to replace. Then decision 0001's own
  layer stays, and our drivers can still be offered upstream on their own.
- **Several bench hosts, or people sharing boards:** add labgrid's coordinator and exporter, and
  compare with Jumpstarter once more (decision 0009).
- **labgrid is no longer maintained,** or a release breaks us repeatedly.
