# 0001: Keep our own bench layer; don't build on Jumpstarter (for now)

- Status: accepted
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
| [embedded-debugger-mcp](https://github.com/adancurusul/embedded-debugger-mcp), [embedded-mcp](https://github.com/Murugayesu/embedded-mcp), jlink-mcp, serial MCPs | mostly permissive | Debug probe (memory, breakpoints, RTT), or build, flash and serial over MCP | partial: single tools |

None of them covers what most of EmbeddedMCP is about:

- a typed device API per project (REST/JSON and text commands described in profiles)
- software updates over the device's own path (IAP phases, version check from the image)
- measurements with the logic analyzer through a wiring map
- running a project's bench suite as one tool with per-test results (`test_run`)
- results built for agents (stable error codes, hints, journal)

## Decision

We keep our own bench layer and don't introduce Jumpstarter (or labgrid) now. Jumpstarter is
the preferred option if a reason from [Revisit when](#revisit-when) comes up.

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

Debug MCP servers such as embedded-debugger-mcp can run next to ours for GDB-level work. They
don't compete with this decision.

## Revisit when

- several bench hosts, or other people sharing the boards
- needing several standard drivers we don't have (power relays, SD muxes, CAN, UDS)
- running EmbeddedMCP away from the bench (e.g. CI in the cloud)
