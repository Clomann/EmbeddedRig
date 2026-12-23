# 0003: Debugging through embedded-debugger-mcp instead of our own tools

- Status: accepted in part (2026-12-23): no debug tools of our own. Which debugger MCP server
  we use is still open, until the spike below.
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

The proposal: use it **next to** EmbeddedMCP, as a second MCP server, and drop our own debug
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
| **embedmcp image** (home lab) | Build the binary in a Rust stage of the Dockerfile; there are no prebuilt releases. Pin a version. | Dockerfile stage |
| **Where it runs** | It speaks MCP over stdio only. The agent starts it through SSH in the embedmcp container: `ssh lab-host docker exec -i embedmcp embedded-debugger-mcp serve`. It reaches `openocd:3333` on the compose network; no new ports. | agent config |
| **Arbitration, debugger → us** | Nothing to do. The OpenOCD config already raises `target_busy` for our operations while any GDB is attached, and this tool is a GDB client. | — |
| **Arbitration, us → debugger** | It doesn't know our leases, so it can attach in the middle of an update and halt the core (our attach event halts it). New CLI command `embedmcp hold TARGET -- COMMAND`: takes the lease for the life of the command, using the shared lease state as `test_run` does. The agent config starts it through that. | ~60 lines, CLI + core |
| **IDE's GDB vs. it** | OpenOCD allows one GDB connection per core, so they exclude each other. Nothing to do. | — |
| **`target_describe`** | Also report the GDB address and the ELF from the target profile, so the agent can pass them to `connect` and `unwind_exception`. | small, core |
| **RTT console** (stays ours) | OpenOCD's own RTT server (`rtt setup`, `rtt server start`) offers channels on a TCP port. Our serial backend reaches it as `socket://openocd:PORT` once it opens ports with `serial_for_url` (shared with [0002](0002-renode-virtual-bench.md)). | profile + ~4 lines |
| **M6 in PLAN.md** | Drop: halt/resume, memory, registers, backtrace, breakpoints, fault decoding on the target. Keep: RTT console, and the ELF tools that need no target (`symbolize`, `size_report`, decoding a fault from a log), if still wanted. | plan |

No change to the layering or the MCP tools of EmbeddedMCP.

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

## Next step

A spike on the bench, with the user's OK since attaching halts the core:
`gdb_memory_map disable` on a second, temporary OpenOCD config, then `connect`, `get_status`,
`read_memory` and `diagnose_fault`, then the same board in Cortex-Debug with that config. The
dummy device has no GDB server, so it can't stand in here; Renode could, once 0002 runs. Then
decide: accepted or not.

The maintainer has decided that EmbeddedMCP gets no debug tools of its own, whatever the spike
shows. If embedded-debugger-mcp fails it, we look for another debugger MCP server. The spike runs
first against Renode's GDB server (the `zephyr-shell-renode` target), which can't harm the board.
