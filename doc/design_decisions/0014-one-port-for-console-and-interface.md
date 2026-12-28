# 0014: The console owns a serial port that a device interface uses too

- Status: accepted
- Date: 2026-12-28

## Context

Many boards have one serial line for everything: the boot log, a shell, and the commands or MCUmgr frames
of the device API. The console and the `serial` transport each opened the port, exclusively. A target with
both on one port could use only the one that came first; the other failed with "Resource temporarily
unavailable".

## Decision

- **The console is the port's only owner.** If an interface with a stream transport names the bench resource
  the console is on, the core opens the console and gives the interface a transport on top of it
  (`core/shared_port.py`). It receives every byte the console does, and sends through it.
- **Nothing to configure.** Naming the same resource is enough. `target_describe` says
  `shares_port_with: console`.
- **Bytes, not text.** The interface gets what arrives before it is decoded, so binary protocols such as
  SMP work as well.
- **It works with every console driver that is a `StreamConsole`**: `serial_console` and `labgrid`. With
  another one, the interface opens the port itself, as before.
- **The port has one speed.** A `baud` at the interface that differs from the console's is a
  configuration error.
- **A text command first waits until the line is quiet**, for 0.1 s and at most 0.5 s. Otherwise the end of
  the boot log, or the reply to something sent through the console, would be taken for its reply.

The interface also gets what the console can do: it goes on after the port disappeared and came back, as a
chip's own USB port does with every reset.

## Alternatives

- **A broker below both** (each opens a "virtual port" of a shared one). The console already has the
  reader thread, the reopening and two drivers; a broker would move all of that for the same result.
- **Text commands on top of `console_send` and `console_expect`.** That works only for text, and only for
  one protocol.
- **Closing one to open the other.** What the device prints in between would be lost.

## Limits

- The device decides what is on the line. A log line in the middle of a reply is part of that reply, unless
  the API profile declares it as an event. An `end` by prompt or line is safer than one by silence.
- A console command that takes longer than 0.1 s to answer can still mix with a text command after it: wait
  for its output with `console_expect` first.
- The console shows the interface's traffic, for SMP its encoded frames. A `console_expect` finds text in the
  replies to device commands as well.
