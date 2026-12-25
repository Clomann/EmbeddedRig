# 0004: Power switches: one outlet per bench resource, one backend per kind of switch

- Status: accepted
- Date: 2026-12-24

## Context

Some tests need the power cut: an update that has to survive a power loss (MCUboot must recover),
a board that hangs so that no reset reaches it, a cold boot. The `PowerSwitch` interface existed
(`set`, `state`, `cycle`) and was mapped as the `power` capability, but nothing implemented or
used it.

The switches differ a lot. Renode's simulated machine, a port of a managed USB hub (one arrives
for the home lab), a relay board with its own command line tool, a smart plug. Several targets
can hang off one switch with several outlets, such as a hub with four ports. And on the
bench, more than the target loses power: a Nucleo board's ST-LINK and its USB-UART get their
power from the same USB cable as the MCU, so they disappear with it and enumerate again.

## Decision

**An outlet is a bench resource.** A bench names each outlet it can switch as a resource of type
`power_switch`, with the backend that switches it and its address:

```yaml
# benches/home.yaml
dut-power: { type: power_switch, backend: uhubctl, location: "1-1", port: 3 }
relay-2:   { type: power_switch, backend: command, on: "relayctl 2 on", off: "relayctl 2 off" }
```

One resource per outlet means one lease per outlet, through the leases that already exist: two
targets on two ports of one hub don't block each other, and no new lease mechanism is needed.

**A target names its outlet and what loses power with it:**

```yaml
capabilities:
  power: { resource: dut-power, powers: [probe, uart-con], powers_timeout: 20 }
```

`driver` and `prefer` work as for other capabilities. Without them a capability now uses the
backend its bench resource names (here `uhubctl`), so the bench decides how an outlet is
switched. `powers` lists other bench resources that lose power with the target. They become
part of the target's lease. Before the power goes off, EmbeddedRig closes the sessions on them.
After it comes back, it waits until each is present again, as `bench_status` checks them (at
most `powers_timeout` seconds), and reports when each one was. One that doesn't come back fails
the operation, by name.

**One operation and one tool surface.** `Lab.power(target, on|off|cycle, off_time)`, exposed as
the MCP tool `power`, as `embeddedrig power TARGET on|off|cycle [--off-time S]` and as
`target.power(...)` in bench suites. It takes the target's lease and is journaled like other
operations, and `journal_export` writes it as `target.power(...)`. The result has the outlet's
state when the switch can tell (`None` otherwise), and warns when the switch reports something
else than was asked for. Power switching is **not gated** as dangerous: cutting the power is a
normal step on a bench, and a profile that wants it gated can still leave the capability out.

**Backends**, each a class registered under `embeddedrig.backends` with `PROVIDES` "power":

| Backend | Switch | On / off / cycle | State |
|---|---|---|---|
| `command` | anything with a command line: home-made relay boards, a vendor's tool | shell commands from the resource (`on`, `off`) | optional `state` command: its output (on/off, 1/0, true/false) or its exit code (0/1) |
| `uhubctl` | a port of a managed USB hub, through [uhubctl](https://github.com/mvp/uhubctl) | `-l LOCATION -p PORT -a on\|off`; `cycle` is uhubctl's own (`-a cycle -d OFF_TIME`) | parsed from uhubctl's port status lines: on when a half of the hub reports `power` |
| `renode` | the simulated machine (`power: { via: flash }`) | off halts the machine's CPUs; on clears the board's RAM (`memory.ram`), resets the machine and lets its CPUs run | what the session last did, else whether Renode runs the machine and its CPUs |

Later: smart plugs, such as a Hue plug through its bridge, as one more backend each, behind the
same capability; nothing else changes. Until then a plug with a command line tool works
through `command`.

## Consequences

- **A probe on the same USB cable goes with the target.** On a Nucleo board the ST-LINK and its
  USB-UART lose power together with the MCU. With `powers: [probe, uart]` EmbeddedRig closes the
  console and any probe session before the cut and waits for both after power on, so the next
  operation opens them again instead of failing on a stale handle. What EmbeddedRig can't check
  it doesn't wait for: a debug probe without a backend that probes it reports `unknown` and counts
  as present. A long-running OpenOCD that owns that ST-LINK loses its adapter with the cut; it has
  to reconnect on its own (or be restarted) before flash and reset work again. That is a matter
  of the bench host's setup, not of EmbeddedRig.
- **The boot output of a powered port is partly lost.** When the console's USB-UART is in
  `powers`, EmbeddedRig opens it again only once it is back, after the MCU has started. A console
  on its own adapter (or Renode's UART socket) stays open and catches the whole boot.
- **The dummy device simulator gets no power control.** Faults come from outside it, as for the
  other negative tests, and the simulator stays minimal. The integration scenario switches a
  `command` outlet whose commands act outside the simulator: they write the outlet's state to a
  file and remove the console's device node, then restore it a moment after power on, as a
  USB-UART on the switched cable does.
- **Renode keeps RAM across `machine Reset`** (checked on Renode 1.16.1: a word the firmware
  doesn't use kept its value). A power cut on a board doesn't. So power on clears the RAM the
  board profile declares (`sysbus ZeroRange`) before the reset; a reset still keeps it, as on a
  board. Without `memory.ram` in the board profile, RAM survives a power cycle in Renode. Flash
  stays as it was: an ELF image is loaded again on the reset, a HEX image (MCUboot and an
  installed update) stays as written. That is what the power-cut tests of an update need.
- **Some switches can't tell their state**, and some hubs report a port off while VBUS stays on
  (uhubctl's README warns about it). The result says what the switch reports, nothing more.
- **uhubctl on Linux needs write access to the hub's USB device**: root, or a udev rule for the
  hub's own node (`ATTR`, not `ATTRS`, so the devices behind the hub keep their permissions). In
  a container it also needs all of `/dev/bus/usb`: uhubctl 2.5.0 crashes when it finds devices
  whose nodes are missing. `/sys` is read-only there, so uhubctl falls back to switching over
  libusb; `args: [-S, -N]` skips the sysfs attempt and doesn't open the devices behind the ports.
  Over libusb, though, the kernel powers a port with a device behind it back on within seconds;
  only sysfs keeps it off. So the backend's `exe` can name a wrapper that has the port switched
  by uhubctl on the host, as root and with sysfs.
  The home lab sets this up (bench-host `5677efb`).
- **A second lease per target**, the outlet's, is held with every lease on that target. That
  is the intent: whoever holds a target can cut its power, and nobody else can.
- **A cut during another operation** works on the same Lab: the lease is its holder's, not one
  operation's, so `power` goes through while `device_update` runs in another thread (an MCP
  client can do the same; tools run in worker threads). The journal records an operation when
  it ends, so its export lists the cut before the update it cut short.
- **In a Renode shared by several targets, a cut leaves the others running** (decision 0002,
  `80a5fd4`): Renode keeps its machines in step, and a paused machine would hold the others, so
  off halts the machine's CPUs instead. While no CPU of the emulation runs, the emulation is
  paused, else its virtual time runs ahead and a machine powered on later boots slowly.

## Testing

- `tests/integration/test_power.py`: the `command` outlet on the dummy bench through the Lab, the
  MCP tool, the CLI and the fixture: on, off, cycle, state (known and unknown), the outlet's
  lease (busy for another session; a target on another outlet stays free), the journal and its
  export, the wait for a resource in `powers` that comes back, one that doesn't, the profile
  checks, and a target without a power capability.
- `tests/integration/test_uhubctl.py`: the `uhubctl` backend against `embeddedrig.testing.fake_uhubctl`,
  a fake executable with uhubctl's options and output format (from uhubctl's source): both halves
  of a USB3 hub switched, a port the hub doesn't have, no hub at the location, uhubctl missing.
- `tests/integration/test_renode.py` (marked `renode`): Zephyr's shell in Renode answers nothing
  while off; after power on it boots (its uptime starts over), and RAM survives a reset but not a
  power cycle.
- `tests/integration/test_dummy_firmware.py` (marked `renode`): cuts during the dummy firmware's
  update, during the upload and while MCUboot copies the image; decision 0002 has the results.

**A real hub (2026-12-24):** a 7-port USB 2.1 hub built from two Realtek RTS5411 chips, both
reporting per-port power switching. `embeddedrig power` switched a free port off, on and through a
3 s cycle, with uhubctl 2.5.0 in a container on the Linux bench; the port's status followed each
time, and the port's LED went out with uhubctl's off (seen on site). After the home lab deploy,
`embeddedrig power can-sniffer` switched port 2 of the hub's other chip, the port of the board's
second cable, which looked like its power: uhubctl reported the port off for 5 s, but the
board's network link and OpenOCD stayed up, so the board took no cut. Checked on site
(2026-12-25): that cable feeds the board's peripherals; the board takes its supply over the
ST-LINK's cable. uhubctl numbers that chip's ports the other way round from the hub's case (its
port 4 is the hub's first), so the sniffer's outlet is port 4, with `powers: [probe, uart-con]`:
the ST-LINK and its virtual COM port go with the board, and the home lab restarts its OpenOCD
when the probe reconnects. Tried the same day, with the user on site: uhubctl's off on port 4
cut the board, which booted afresh (REST answered again 8–9 s later), and the ST-LINK came
back. But the port stayed off for only 0.5–1.5 s: the Linux kernel powers a port with a device
behind it back on. Through the port's `disable` file in sysfs, which uhubctl uses where it can,
the port stayed off as long as wanted (5.7 s tried). The container can't write `/sys`
(Docker's AppArmor profile, and it runs as a user), hence `-S -N`. The analyzer's port (3 by
uhubctl) stayed off until switched on again. The home lab chose a small service as root on the
host over a container without AppArmor confinement: it runs uhubctl with sysfs for a list of
allowed ports only, and the outlets reach it through a client named by the backend's `exe`.
Through it the port stayed off for the whole 8.6 s and 21 s tried (in test containers on the
bench, with every capability dropped); the board booted afresh about 7.5 s after the power came
back. During the cut OpenOCD's Tcl port kept answering, but its `poll` failed ("Fail reading
CTRL/STAT register"), so bench status now asks for that (`check_present`).
