# 0018: A bench supply is an outlet that can measure

- Status: accepted, extends [0004](0004-power-switches.md)
- Date: 2026-12-29

## Context

A bench supply can cut a board's power like any outlet, and it can also measure what the board draws, e.g. to
compare the sleep current of two firmware versions. There was a `PowerSupply` interface with a capability of its
own, `supply`, which nothing implemented.

## Decision

- **An output is a `power_switch` resource** with `backend: scpi`. So power cuts, `powers`, leases, waiting for the
  device and power on demand work as with any other outlet. `PowerSupply` and `supply` go.
- **Voltage and current limit come only from the bench profile**, and are sent before every switching on. No operation
  sets them: a wrong voltage destroys a board, and whoever wired the bench knows the right one.
- **The supply is asked for errors before its output goes on.** One that refuses the voltage stays off.
- **`power_measure` is an operation of its own**, for any outlet that can measure.
- **No list of models.** The defaults are the common commands (`OUTP`, `VOLT`, `CURR`, `MEAS`); a supply that spells
  them differently replaces single ones in the profile, from its manual.
- **Plain TCP**, without a VISA library. Supplies with USB only need another way, once somebody has one.

## Consequences

- Not tried on a real supply yet, only against a simulated one that was written from the same understanding.
- The readings are as fast as the supply answers, often a few per second. Short current peaks need a scope or a power
  analyzer.
- `power off` switches the output off. Current can still flow into the board from other cables, e.g. a USB-UART.
- The multimeter and the oscilloscope of the roadmap can use the same connection to the instrument.
