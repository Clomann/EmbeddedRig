# 0017: GPIO lines by signal name, driven by any command line tool

- Status: accepted
- Date: 2026-12-29

## Context

Some boards need a pin held or a button pressed: a boot pin before a reset, a wake-up button, a "ready" output to
read. The `Gpio` interface existed, but nothing implemented or used it. What drives such lines differs from
bench to bench: a relay board, a USB adapter, the host's own pins, a spare microcontroller.

## Decision

- **An adapter is a bench resource** of type `gpio`, with all its lines. So one target leases the whole adapter,
  unlike the outlets of [0004](0004-power-switches.md), which are switched one by one for several targets. Two
  targets that share an adapter need two resources, each with the same commands.
- **Lines have signal names**, from the target's `wiring` like the analyzer's channels: `BOOT0: { gpio: pins.4 }`.
- **`command` is the only backend for now.** Every adapter has a command line tool or gets one in a few lines. A
  library's backend comes when a real adapter needs it, labgrid's first ([0008](0008-labgrid-for-bench-drivers.md)).
- **Driven lines are released when the lease ends**, if the adapter can. A forgotten boot pin would
  otherwise stop the board from starting for whoever comes next. An adapter without `release` keeps the last level.
- **A pulse is one operation**, as an agent's own calls are too slow and irregular to press a button.
- **A read that fails is an error**, never a level.
- **Not gated as dangerous**, for the same reason as power.

## Consequences

- On the command line the lease ends with the command, so there only a pulse is of use where a line can be
  released, unless something else holds the lease.
- A server that is killed leaves its lines driven. Unlike outlets, they aren't switched off at the next start.
- EmbeddedRig can't check that a line may be driven: against an output of the target it is a short circuit. That
  is for whoever wires it, e.g. with a series resistor.
