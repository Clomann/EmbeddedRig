# 0003: Debugging through embedded-debugger-mcp instead of our own tools

- Status: accepted (2026-12-23): no debug tools of our own; the debugger is embedded-debugger-mcp,
  with a plain-GDB backend in our fork (spike below). Amended by
  [0006](0006-embedded-debugger-mcp-as-the-debug-backend.md): EmbeddedRig calls it as the backend
  of its debug capability instead of only standing next to it.
- Date: 2026-12-22

## Context

Milestone M6 in [PLAN.md](../../PLAN.md) plans our own debug tools: halt and resume, memory and
registers, backtrace, breakpoints, symbols, Cortex-M fault decoding, and an RTT console.
[embedded-debugger-mcp](https://github.com/adancurusul/embedded-debugger-mcp) (MIT, Rust, active
since 2025) already offers most of this as an MCP server:

- target control: halt, run, step, reset, status
- memory read and write, breakpoints
- `diagnose_fault` (Cortex-M SCB fault registers, PC/SP/LR) and `unwind_exception` (stack mapped
  to source lines, with the ELF)
- flash and RTT (with defmt decoding)
- safety switches: no memory writes and no flash erase unless enabled

The proposal: use it **next to** EmbeddedRig, as a second MCP server, and drop our own debug
tools from M6.

## How it would reach the board

It has two backends:

- **probe-rs** opens the probe over USB itself. That isn't possible on our bench: the long-running
  OpenOCD owns the ST-LINK, which the IDE's GDB shares too.
- **OpenOCD** connects to the GDB port of a running OpenOCD (`openocd:3333` for the CM7). This is
  the one we would use. It is marked **experimental**, and its author validated it only on an
  ESP32-S3. **Flash and RTT are probe-rs only.** Halt, run, step, reset, memory, breakpoints and
  fault diagnosis go through GDB and should work on Cortex-M, which only a spike on the H745
  shows.

So we would get: target control, memory, breakpoints, fault diagnosis and unwinding. Not
through it: flashing (we have it) and RTT (see below).

## What would change

| Where | Change | Size |
|---|---|---|
| **OpenOCD config** (home lab) | It needs `gdb_memory_map disable`, or it rejects the connection. That also affects the IDE's GDB: without the memory map GDB doesn't know where flash is and sets software breakpoints there, which fail. `gdb_breakpoint_override hard` makes OpenOCD use hardware breakpoints instead; whether Cortex-Debug still works the same needs checking. | 2 lines, but it changes your own debugging |
| **embeddedrig image** (home lab) | Build the binary in a Rust stage of the Dockerfile; there are no prebuilt releases. Pin a version. | Dockerfile stage |
| **Where it runs** | It speaks MCP over stdio only. The agent starts it through SSH in the embeddedrig container: `ssh lab-host docker exec -i embeddedrig embedded-debugger-mcp serve`. It reaches `openocd:3333` on the compose network; no new ports. | agent config |
| **Arbitration, debugger → us** | Nothing to do. The OpenOCD config already raises `target_busy` for our operations while any GDB is attached, and this tool is a GDB client. | — |
| **Arbitration, us → debugger** | It doesn't know our leases, so it can attach in the middle of an update and halt the core (our attach event halts it). New CLI command `embeddedrig hold TARGET -- COMMAND`: takes the lease for the life of the command, using the shared lease state as `test_run` does. The agent config starts it through that. | ~60 lines, CLI + core |
| **IDE's GDB vs. it** | OpenOCD allows one GDB connection per core, so they exclude each other. Nothing to do. | — |
| **`target_describe`** | Also report the GDB address and the ELF from the target profile, so the agent can pass them to `connect` and `unwind_exception`. | small, core |
| **RTT console** (stays ours) | OpenOCD's own RTT server (`rtt setup`, `rtt server start`) offers channels on a TCP port. Our serial backend reaches it as `socket://openocd:PORT` once it opens ports with `serial_for_url` (shared with [0002](0002-renode-virtual-bench.md)). | profile + ~4 lines |
| **M6 in PLAN.md** | Drop: halt/resume, memory, registers, backtrace, breakpoints, fault decoding on the target. Keep: RTT console, and the ELF tools that need no target (`symbolize`, `size_report`, decoding a fault from a log), if still wanted. | plan |

No change to the layering or the MCP tools of EmbeddedRig.

## Safety

Halting or stepping changes what the board does, so it is not a read-only action. On the real
board the same rule applies as for flashing: only with the user's OK. Keep its memory writes and
flash erase disabled in its config (`security.allow_memory_write`, `allow_flash_erase`).

## Risks

- **Experimental backend:** the OpenOCD path is the less tested one, and not tested on Cortex-M by
  its author. Register numbering is ARM's, which suits us.
- **Your own debugging:** `gdb_memory_map disable` is global in OpenOCD. If Cortex-Debug gets
  worse with it, we'd have to switch the setting per session, and the tool loses its appeal.
- **Small project:** one main author. MIT allows a fork if it stalls.

## Renode

Renode has its own GDB server ([0002](0002-renode-virtual-bench.md)). The tool's OpenOCD backend
speaks plain GDB protocol, so it may work against Renode too. Unverified: it may send
OpenOCD-specific `monitor` commands that Renode doesn't know.

## Spike results

**Against Renode (2026-12-23):** embedded-debugger-mcp v0.4.0 (`b6d4d8b`, built from source:
12 minutes, a 22 MB binary; MCP over stdio through rmcp 0.3.2) with `backend: openocd` against
Renode 1.16.1's GDB server, on the dummy firmware v0.1.1 (machine from its release script). An
MCP client called each tool; Renode's instruction counter and the firmware's console were the
ground truth.

| Works | Doesn't work |
|---|---|
| `connect` | `run`: it sends `monitor resume`, which Renode doesn't know; Renode prints the error and answers `OK`, so the tool reports success while the core stays stopped |
| `read_memory`: the vector table matches the ELF | `reset`: `monitor reset run`, refused (`E9999`) or without effect |
| `write_memory`, and with `security.allow_memory_write = false` it is refused | Registers: `monitor reg pc` makes Renode list all registers, and the tool takes the first value, **r0**, as PC, SP and LR alike, without an error. `get_status`, `halt`, `step`, `diagnose_fault` and `unwind_exception` report that wrong PC |
| `set_breakpoint` and `clear_breakpoint` (accepted, not tried for a hit) | Leaving the board running: attaching stops the core (also with `halt_after_connect: false`), and neither `run` nor `disconnect` starts it again |
| `diagnose_fault`'s fault registers (read as memory) | |

Plain GDB packets work with Renode: `c` resumed the core and the console answered again; `^C`
stopped it. The tool only uses OpenOCD's own `monitor` commands for execution control and
registers, so **Renode can't stand in for the OpenOCD path**; on a real OpenOCD these commands
exist and print what the tool parses (`pc (/32): 0x...`). Two findings hold either way:

- **Memory writes are allowed by default** (`allow_memory_write = true` in its config). Our
  configuration has to turn them off, as the Safety section assumes.
- Failures can look like success: an unknown `monitor` command still ends in `OK`, and a register
  is parsed from whatever text comes back. Check the state yourself before trusting a result.

**Plain-GDB backend, against Renode (2026-12-23):** a new `backend: "gdb"` for
embedded-debugger-mcp, next to `openocd` and `probe-rs`, which stay unchanged. It uses
standard packets only:
- Registers come from the server's target description, which Renode provides.
- `run`, `halt` and `step` send `c`, `^C` and `s`, and the backend tracks the run state. Tools
  refuse to act on a running core instead of hanging.
- `disconnect` removes the session's breakpoints and leaves the core running.
- Reset reports that it is unsupported; reset belongs to the bench.

About 650 lines of code and 300 of tests. A fake GDB server drives the unit tests; upstream's
tests and format check pass, and clippy finds nothing beyond what its unchanged `main` already
shows with a newer Rust. Run against Renode the same way as the spike above, all 28 checks pass:
- PC and SP match Renode.
- A breakpoint is hit and named as the halt reason.
- Steps move one instruction.
- The console answers after `run` and after `disconnect`.

**Plain-GDB backend, on the real board (2026-12-23):** the CAN sniffer's CM7, through the lab's
OpenOCD 0.12 (ST-LINK in hla mode). Ground truth was OpenOCD's own view over Tcl and the
firmware's web server. Nothing was written, flashed or reset. All 23 checks pass after two fixes:
- **No-ack mode.** While the core runs, OpenOCD sends keep-alive packets and blocks until they
  are acknowledged, so it froze between tool calls. The backend now asks for `QStartNoAckMode`.
- **Stepping off breakpoints.** OpenOCD steps without regard to breakpoints, so `step` and `run`
  from a breakpoint stopped there again. The backend moves off it first, as GDB does.

Renode passes all 28 checks again with both fixes.

**Reset (2026-12-23):** the GDB protocol has no standard reset, so the backend uses the server's
own `monitor reset halt`.
- It checks the reply and that the target then reports a halt, and continues when the target
  should run.
- On the real board (one reset, with the user's OK) the CM7 halted at the reset vector in flash,
  as OpenOCD saw it too. After `run` the firmware booted and its web server answered after 7 s.
- On Renode, which answers `E9999`, reset reports an error and a running core keeps running.

**Both cores (2026-12-23):** the lab's OpenOCD first ran `stlink.cfg` (hla mode, one core only)
without `DUAL_CORE`. It now runs `stlink-dap.cfg` with `OPENOCD_DUAL_CORE=1`, CM7 on 3333 and
CM4 on 3334 (bench-host `2230215`, `cb2f0d4`). The read-only check passes 26/26:
- on the CM4 alone: halt, registers, memory, step and a breakpoint match OpenOCD, while the
  CM7 keeps running and its web server answers
- with both cores in one server: one session per core, each reporting its own core; halting
  and running one leaves the other alone
- the bench's "debugger attached" flag stays set until the last session closes

**QEMU (2026-12-24):** QEMU 7.2 (`-M netduinoplus2 -s -S`) works the same: halt at the reset
vector, registers, step, run, halt and detach; `reset` reports an error, as on Renode. Renode's
stock STM32F4 demo also reproduces the `openocd` backend's false results for upstream (PC, SP
and LR all read r0; `run` says OK and the core stays stopped).

The sniffer's CM4 was found in its HardFault handler (forced from an imprecise bus fault); that
is the firmware's state, not the tool's.

On Renode, stepping a core halted in `wfi` executes nothing until an interrupt wakes it.
Renode also announces the halt with an unasked stop reply on connect; the backend handles it.

The change lives in a local copy for now (`feat/gdb-backend`). The plan:
1. The user forks the project.
2. An issue upstream comes first, then small PRs: the backend, then memory writes off by
   default, a behaviour change for the maintainer to decide.
3. Our bench uses the fork until upstream merges.

## Next step

A spike on the bench, with the user's OK since attaching halts the core:
`gdb_memory_map disable` on a second, temporary OpenOCD config, then `connect`, `get_status`,
`read_memory` and `diagnose_fault`, then the same board in Cortex-Debug with that config. The
dummy device has no GDB server, so it can't stand in here; Renode could, once 0002 runs. Then
decide: accepted or not.

The maintainer has decided that EmbeddedRig gets no debug tools of its own, whatever the spike
shows. If embedded-debugger-mcp fails it, we look for another debugger MCP server. The spike
against Renode is done, and so is the plain-GDB backend, tested on Renode and on the real
board's CM7 and CM4, reset included (above). The patch lives on the branch `feat/gdb-backend`
of the user's fork (github.com/Clomann/embedded-debugger-mcp), a submodule at
`third_party/embedded-debugger-mcp`; the home lab builds it into the embeddedrig image with memory
writes and flash erase off. The fork also has the two upstream PR branches: `pr/gdb-backend`
and, stacked on it, `pr/memory-write-off`. Still open:
- the ELF matching the board's image, for symbols: the Release ELF is a later build
- the upstream issue and the two PRs, posted by the user
