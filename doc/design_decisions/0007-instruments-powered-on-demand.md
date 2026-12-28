# 0007: Instruments powered on demand: switched on when used, off when idle

- Status: accepted, extended by [0015](0015-everything-powered-on-demand.md) to consoles, interfaces and probes
- Date: 2026-12-25

## Context

The bench's Saleae sits on a port of a managed USB hub, and it should be off while nobody
captures: it draws power and keeps Logic 2 busy. Decision 0004 switches a target's power and
waits for what loses power with it (`powers`). Nothing switches an instrument of the bench on
for an operation and off afterwards.

Bench status also couldn't tell whether the Saleae was there. The backend's check only asks
whether Logic 2's automation port answers, and Logic 2 runs whether the analyzer is plugged in
or not.

## Decision

**A bench resource names its outlet.** The outlet is a `power_switch` resource of the same bench
(decision 0004). `idle_off` is how long the resource stays on after its last use, in seconds
(`null`: until the lease ends). `settle` is how long to wait after switching it on before it
counts as present (default 0), for an instrument that comes up in stages; `timeout` is how long
to wait for it after that.

```yaml
# benches/my-bench.yaml
la:       { type: logic_analyzer, backend: saleae, host: logic2, port: 10430,
            power: { switch: la-power, idle_off: 300, settle: 15, timeout: 60 } }
la-power: { type: power_switch, backend: uhubctl, location: "1-1", port: 3 }
```

**When it's switched.**
- **On:** before an operation uses a capability on the resource, EmbeddedRig switches its outlet
  on, unless the target's runtime already did. It then waits until the resource is present, as
  `bench_status` checks it. Only then does the factory select the backend, so a backend that
  needs the device sees it.
- **Notice:** the result has a warning when the outlet was switched on: what was switched and
  how long it took to be there.
- **Already on:** an outlet found on is taken over and switched off like one this runtime switched
  on, since the point is to keep it off when nobody uses it.
- **Off:** after `idle_off` seconds without an operation on the target, and at the latest when the
  target's lease ends (release, idle release, `Lab.close`). Nothing is left on that nobody holds.
- **Off, step by step:** the sessions on the resource are closed first, so the next use opens
  them again.
- **Doesn't come back:** if the resource isn't present within `timeout`, the operation fails with
  `resource_unavailable`, naming the resource and its outlet. The outlet is switched off again
  if it was off before.

**One lease.** A target's lease covers the outlets of the resources it uses. So another process
can't switch an analyzer off while this one captures, and the CLI can't switch on one that the
MCP server holds.

**Bench status says `off`** for a resource whose outlet is off: it will be switched on when used.
It isn't checked further.

**A backend can check the instrument itself:** an optional `check_present(ctx, config) -> str |
None`, next to `check_available`. Bench status and the wait after switching on use it where a
backend has one. The Saleae backend's asks Logic 2 for its devices: the one in `device_id`, or
any real one. So bench status now reports an analyzer that is unplugged or switched off as
unavailable, instead of OK because Logic 2 answers.

Applied to capabilities only: instruments are used by operations. A console, a device interface
or a probe reads or holds a connection between operations, so switching it off when idle would
cut what it does in the background.

## Consequences

- **The first capture after an idle period takes longer:** the analyzer enumerates, and on
  this bench Logic 2 restarts when it reconnects. Tried there (2026-12-25): Logic 2 listed
  the Saleae 0.7 s after its port came on, but the capture then failed with
  `LIBUSB_ERROR_NO_DEVICE`. The analyzer shows up without firmware, Logic 2 loads it, the
  analyzer reconnects under a new address, and Logic 2 is restarted twice (4 and 9 s
  after the port came on); it is stable after about 11 s. Hence `settle`; `timeout` covers the
  rest. Switching off after `idle_off` worked as planned.
- **A CLI command switches the analyzer on and off again for each run,** since its lease ends when
  it exits. A long session belongs in the MCP server or under `embeddedrig hold`.
- **Linux can switch a hub port back on by itself.** This happened with the ST-LINK on the
  bench's hub, within 0.5 s: the kernel re-powers a port that was switched off behind its back,
  unless the port's own `disable` file in sysfs switches it off. The Saleae's port stayed off.
  Where a port comes back, the outlet has to switch through sysfs; that is the bench host's
  setup, not EmbeddedRig's.

## Testing

- `tests/integration/test_power_on_demand.py`: the dummy bench's analyzer behind a `command`
  outlet, reached through a link that listens only while the outlet is on.
  - `off` in bench status, on with a warning at the first capture, the outlet in the target's
    lease, no switching within `idle_off`.
  - Off after `idle_off`, on again at the next capture, off when the Lab closes.
  - An analyzer that doesn't come back: `resource_unavailable` within `timeout`, and the outlet
    switched off again.
  - An analyzer that comes up in stages (there, gone, back): with `settle` it counts as present
    only when it is back.
- `tests/integration/test_logic_analyzers.py`: bench status against the headless Logic 2 server
  reports its simulated Logic 8 as present, and an analyzer it doesn't list as unavailable.
- `tests/unit/core/test_config_loader.py`: the outlet must be a `power_switch` of the same bench,
  not powered on demand itself.
