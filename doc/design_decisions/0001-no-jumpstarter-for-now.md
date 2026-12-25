# 0001: Keep our own bench layer; don't build on Jumpstarter (for now)

- Status: superseded on 2026-12-25 by [0008](0008-labgrid-for-bench-drivers.md) (labgrid is used as a
  library for bench drivers), [0009](0009-jumpstarter-postponed.md) (Jumpstarter stays postponed, after
  a trial) and [0010](0010-lava-not-adopted.md) (LAVA). Still valid: the comparison with the other
  projects, the rules under [Consequences](#consequences) and the ideas to take over.
- Date: 2026-12-22
- Replaces the open decision "wrap labgrid and pytest-embedded concepts or stay standalone" in
  [PLAN.md](../../PLAN.md).

## Context

EmbeddedMCP reaches bench tools (debug probe, UART, logic analyzer, later a scope and power
switches) through capability interfaces, factories and backends of its own. Its own leases keep
operations on one target from colliding. Several open-source projects already cover much of
this bench layer, so we checked whether to build on one of them instead.

## Prior art we checked

| Project | License | What it covers | Overlap |
|---|---|---|---|
| [Jumpstarter](https://github.com/jumpstarter-dev/jumpstarter) | Apache-2.0 | HIL framework: exporter on the bench host, client over gRPC, 60+ drivers (probe-rs, pyserial, network, power, CAN, sigrok, …), leases, pytest (`JumpstarterTest`), CLI, its own MCP server (`jmp mcp serve`). Local and direct modes; Kubernetes only for shared labs. | high: bench layer, leases, remote access |
| [labgrid](https://github.com/labgrid-project/labgrid) + [labgrid-mcp](https://github.com/onurcelep/labgrid-mcp) | LGPL-2.1+ / Apache-2.0 | Mature HIL library: resources, drivers, strategies, coordinator, reservations, pytest. Oriented to embedded Linux boards. labgrid-mcp adds console, power, IO and opt-in flash tools, and keeps test execution out of MCP by design. | high: bench layer, leases |
| [pytest-embedded](https://github.com/espressif/pytest-embedded) (Espressif) | MIT | pytest plugin with a `dut` fixture (`expect` on serial) and services for serial, OpenOCD, QEMU, Wokwi and ESP-IDF. Flashing only for Espressif and Arduino. | medium: pytest plugin, console |
| [OpenHTF](https://github.com/google/openhtf) (Google) | Apache-2.0 | Hardware test framework for production tests: plugs, phases, measurements with limits and units. Its own test runner. | low: measurements, reporting |
| [LAVA](https://github.com/Linaro/lava) | GPL-2.0 | Board-farm CI with server and dispatchers, for Linux devices | low, and much heavier |
| [tbot](https://github.com/Rahix/tbot) | GPL-3.0 | Python automation of U-Boot and Linux shells | low: bootloader and Linux focus |
| [Robot Framework](https://github.com/robotframework/robotframework) | Apache-2.0 | Generic keyword-based test runner | none as a bench layer; at most another front end |
| Zephyr twister | Apache-2.0 | Zephyr's test runner | none outside Zephyr |
| [Renode](https://github.com/renode/renode) | MIT | Simulates whole MCUs and runs the real firmware | none: it complements a bench |
| [embedded-debugger-mcp](https://github.com/adancurusul/embedded-debugger-mcp) | MIT | Debugging over MCP (memory, breakpoints, RTT, fault diagnosis) via probe-rs or OpenOCD | partial: debugging, which we haven't built (M6) |
| embedded-mcp (two projects), jlink-mcp, serial MCPs | mostly MIT | Build, flash and serial, or J-Link debugging, over MCP. One of the embedded-mcp repositories is gone, the other inactive. | partial: single tools |

None of them covers what most of EmbeddedMCP is about:

- a typed device API per project (REST/JSON and text commands described in profiles)
- software updates over the device's own path (IAP phases, version check from the image)
- measurements with the logic analyzer through a wiring map
- running a project's bench suite as one tool with per-test results (`test_run`)
- results built for agents (stable error codes, hints, journal)

## Decision

We keep our own bench layer and don't introduce Jumpstarter (or labgrid) now. Jumpstarter is
the preferred option if a reason from [Revisit when](#revisit-when) comes up.

The other frameworks were not adopted either. labgrid, LAVA and tbot are built around embedded
Linux boards. OpenHTF and Robot Framework bring their own test runner, where we use pytest.
pytest-embedded is centred on Espressif's tool chain and has no device API, updates, leases or
MCP. Renode and embedded-debugger-mcp don't compete with this decision; they can be used next
to EmbeddedMCP (see [Ideas to take over](#ideas-to-take-over)).

## The option we rejected

How the architecture would look on top of Jumpstarter. Source:
[images/0001-jumpstarter-option.drawio](images/0001-jumpstarter-option.drawio).

![Architecture on top of Jumpstarter (not adopted)](images/0001-jumpstarter-option.png)

- Red: Jumpstarter used as is: client, exporter with upstream drivers, optional controller,
  and its own front ends.
- Orange: our code, rewritten as Jumpstarter driver packages (openocd, saleae-logic2, scpi,
  dummy).
- Unchanged: front ends, device interfaces, profiles, test runs, journal, results.
- Changed: the bench backends become one `jumpstarter` adapter; "resource sessions" become one
  Jumpstarter client per exporter; leases gain an exporter lease; remote serial and HTTP run as
  streams through the exporter.

## Reasons

- **It would make the system more complex, not simpler.** It adds a layer (client, exporter,
  gRPC), a service on the bench host with its own config next to our profiles, a large dependency
  with its own release cycle, and a second lease concept. Errors would pass through it before
  they reach our error codes.
- **It saves little code.** It would replace our probe-rs backend (42 lines), the serial console
  (143) and the resource sessions plus part of the leases (~100): about 300 of 7,700 lines.
  OpenOCD (203) and Saleae Logic 2 (237) have no upstream driver, so we would rewrite them as
  Jumpstarter drivers rather than drop them.
- **We already solved remote access.** EmbeddedMCP runs next to the bench in the home lab and is
  reached over an SSH tunnel; one process owns the leases.
- **Its main strengths aren't needed yet.** Sharing boards between people and hosts, access
  policies and a large driver catalogue matter for shared labs, not for one bench and one
  developer.
- **Maturity.** Its MCP server had a crash regression in 0.9 (issue #896). labgrid is mature but
  built around embedded Linux boards; labgrid-mcp is a young one-person project.

Licenses were not a reason: Jumpstarter (Apache-2.0) and labgrid (LGPL-2.1+) can both be used
and changed in professional work.

## Consequences

Adding Jumpstarter later should stay cheap (a few days, mostly deployment and testing on the real
bench). To keep it that way:

- **Reach tools that run as a service by host and port**, not by opening USB devices directly
  (OpenOCD Tcl, Logic 2 gRPC, device HTTP). A Jumpstarter exporter can then forward the ports,
  and our backends keep working unchanged.
- **Keep lease logic in `core/leases.py`.** Taking a target would then also take a lease on its
  exporter, in one place.
- **Don't build our own coordination across machines** (lease server, board inventory, user
  identities). That is what Jumpstarter is for.

A `jumpstarter` backend or stream transport would be one more plugin behind the existing
capability interfaces; the core and the MCP tools would not change.

## Ideas to take over

- **`expect` on the console** (pytest-embedded): `target.console.expect(pattern, timeout)` in
  bench tests, rather than reading lines and matching by hand.
- **Measurements with limits and units** (OpenHTF): a measurement declares its expected range,
  and the result says pass or fail together with the value.
- **Debugging next to ours** (embedded-debugger-mcp): a candidate for M6 instead of building
  our own GDB tools. It attaches through OpenOCD's GDB port, so it must be known to the
  `target_busy` arbitration.
- **A virtual bench** (Renode): the real firmware without hardware, next to the dummy simulator
  (which stays minimal). Worth it only if Renode models the peripherals the firmware needs.

## Revisit when

- several bench hosts, or other people sharing the boards
- needing several standard drivers we don't have (power relays, SD muxes, CAN, UDS)
- running EmbeddedMCP away from the bench (e.g. CI in the cloud)
