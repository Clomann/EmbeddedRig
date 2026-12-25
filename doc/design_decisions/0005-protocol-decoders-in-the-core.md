# 0005: Decode protocols in the core, from the captured samples

- Status: accepted
- Date: 2026-12-24

## Context

M4 needs protocol decoders (UART, SPI, I2C, CAN) on logic analyzer captures, with the lines
named by the target's wiring (`SPI_MOSI`, not `ch3`). Two places can decode:

- **The core**, from the samples every `LogicAnalyzer` returns: the levels of each channel over
  time, as a CSV file.
- **The analyzer's own software**, behind the capability interface. Logic 2 has mature
  analyzers (Async Serial, SPI, I2C, CAN), and the automation API runs them on a capture
  (`add_analyzer`, `export_data_table`).

## Decision

Decode in the core (`embeddedrig.core.decoders`), on the samples. Analyzer software doesn't decode
for us for now.

- The same decoders work with every analyzer backend (the dummy, Saleae, later sigrok or a
  simulator's GPIO) and on recorded capture files, with no analyzer attached.
- The `LogicAnalyzer` interface stays one method (capture). An A/B test between two analyzers
  compares samples, and the frames on top follow from them.
- Logic 2's analyzer settings are keyed by the labels of its UI (`Bit Rate (Bits/s)`,
  `8 Bits per Transfer (Standard)`; the CAN analyzer names its input `CAN`, the UART analyzer
  `Input Channel`), and its data table holds display strings. Mapping that for each protocol is
  backend code to maintain, and its output still has to be renamed to signals.
- A decoder is a function of the lines, so generated waveforms test it without hardware.

What we give up: Logic 2's handling of real-world trouble (glitch filters, autobaud) and its
many other protocols, and long or fast captures go through a CSV of every change, which a
native analyzer avoids. If that matters later, a backend can offer decoding as an optional
capability that the factory prefers, with the core decoders as the fallback, and an A/B test can
run both on one capture.

## What Saleae's simulated devices offer for testing

The simulated devices of the automation server (the simulated Logic 8 is `F4243`) record random
levels on every channel; Saleae's demo mode documentation calls it randomly generated simulation
data. Protocol-shaped simulation data needs analyzers added before the capture, which the
automation API doesn't allow: `start_capture` ignores the app's analyzers, and `add_analyzer`
refuses while a capture runs. Saved captures (`.sal`) are an undocumented binary format, so
generated waveforms can't be given to Logic 2's analyzers either. The dummy device simulator
stays as it is (no protocol output, no knobs). So:

- The decoders are tested on generated waveforms (`tests/unit/core/test_decoders.py`); CAN's
  CRC is checked against the check value of the CRC catalogue.
- End to end, the dummy device's PWM in `measure` mode (1 kHz, 50 %) decodes as UART: it is 'U'
  (0x55) after 'U' at 2000 baud, through the MCP tools, fresh and on a recorded capture.
- The A/B over both analyzers checks that measuring and decoding a recorded file agree with the
  edges in it (random levels on the simulated Logic 8).
- Not tested yet: real traffic from a board through a real analyzer. That needs the bench's
  wiring (which board line goes to which analyzer channel) in the target profile.
