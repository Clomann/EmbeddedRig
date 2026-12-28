# 0015: Any resource can be powered on demand, a whole board included

- Status: accepted, extends [0007](0007-instruments-powered-on-demand.md)
- Date: 2026-12-28

## Context

Decision 0007 switches an instrument on when it is used and off when it is idle. It left out consoles, device
interfaces and probes, as they hold a connection between operations. But a bench with several boards on a
managed USB hub keeps all of them running day and night, although most are used for a few minutes a day.

The obvious rule, "off when no data went over the port for 10 minutes", was measured on a real hub (Linux
counts the transfers of each USB device in `urbnum`). It tells an idle ESP32 or USB-UART, but never a debug
probe, which OpenOCD polls about 120 times a second, or a network adapter with its broadcasts. It would also
cut the power during a long test on a silent console.

## Decision

- **Use decides, not traffic.** What EmbeddedRig knows is exact: an operation runs, or a target is leased.
- **`power` works for every resource**: serial ports, probes, network endpoints, GDB servers. It is opt-in for
  each resource, so a board that has to keep running simply doesn't get it.
- **A resource can need several outlets**: `power: { switch: [board-power, net-power] }`, e.g. a board and the
  network adapter it is reached through. They go on in this order. Resources can share an outlet; it goes off
  when all of them are idle, after the longest `idle_off`.
- **`power off` means off.** An outlet that was switched off by the `power` operation isn't switched on by the next
  operation, so power cut tests work as before. That lasts until `power on`, or the end of the lease.
- **`hold` and the direct debug mode** switch on what the other program may use, and it stays on meanwhile.
- **A server that starts switches off what is on and belongs to no lease**, as after a crash or a restart of
  the host. Without this, such an outlet would stay on until its target is used again.
- **Off isn't broken:** `target_describe` counts a capability whose outlet is off as usable and says so.

## Consequences

- **Each start is a cold boot.** The first operation waits until the board is there (`settle`, `timeout`), its
  RAM is empty, and console output from before is gone.
- **What a board does on its own ends with the idle time**, e.g. logging or a long measurement. Use `hold`, or
  no `power` for that resource.
- **A CLI command switches the board on and off again**, as its lease ends with it. A longer session belongs in
  the MCP server or under `embeddedrig hold`.
- **Something switched on by hand** at an outlet with `power` goes off when the server starts.
- **Suspending the host** is the bench's own matter: stop the server first, which switches off what it holds.
