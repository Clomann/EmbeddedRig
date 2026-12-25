# 0011: CAN as its own backend on python-can

- Status: accepted
- Date: 2026-12-26

## Context

A target can have a CAN bus as its interface, or as what it measures. A test then has to send frames,
wait for an answer, and see everything the device sends without losing a frame. Two questions:
which library drives the adapter, and whether the driver is a labgrid driver, as decision
[0008](0008-labgrid-for-bench-drivers.md) planned.

## Decision

- **[python-can](https://python-can.readthedocs.io) opens the adapter.** It supports SocketCAN on Linux,
  and PCAN, Kvaser, Vector, gs_usb/candleLight, slcan and others, partly also on macOS and Windows. Its
  `virtual` interface connects two users in one process, which is all the tests need.
- **It is our own backend** (`python-can`, capability `can`), **not a labgrid driver.** labgrid has nothing
  for CAN, so a driver would be our code either way. Inside labgrid it would add a resource class, a
  driver class and the lock around labgrid's call stack, and give nothing back. If labgrid's maintainers
  want one, a small driver there can open the same `can.Bus`.
- **It works like the console.** A thread buffers all frames; readers pass a cursor. `can_expect` counts
  only frames after the last send, reset, flash or match. The bus opens at the first operation and
  stays open until the lease ends.
- **Frames are text, as for can-utils' `cansend`:** `123#DEADBEEF`, `18DB33F1#0201`, `123#R`, `123##1AABB`.
  Patterns for `can_expect` and the filter of `can_read` use the same form, with `?` for a hex digit
  and `*` for any further data. An agent and an engineer both know this form, and it fits in a journal line.
- **`can_send` keeps a rate** (`interval_ms`) by itself, because an agent's own calls are too slow and
  too uneven for that. The times are computed from the start, so they don't drift.

## Not included

- **Signal names (DBC files), ISO-TP and UDS.** `cantools`, `can-isotp` and `udsoncan` exist for these; they
  come when a target needs them. For automotive diagnostics as a whole, see decision
  [0009](0009-jumpstarter-postponed.md).
- **CAN as a transport for the device API** (`device_call` over CAN). It needs a real device's protocol.
- **Setting up the network interface.** `ip link set can0 up type can bitrate 500000` needs root and
  belongs to the bench host.

## Limits

- The bus of a target belongs to its lease, like every resource. Two targets on one bus need two
  adapters, or one target profile for both.
- Timestamps are those of python-can: from the adapter or the kernel where they have them, otherwise
  from the time of reading.
- No real adapter has been tried: the bench has none. The tests cover the virtual bus, a flood, a
  buffer that overflows and a full transmit queue.
