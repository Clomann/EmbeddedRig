# 0006: embedded-debugger-mcp as the backend of the debug capability

- Status: accepted (2026-12-24); steps 1 and 2 built
- Amends [0003](0003-embedded-debugger-mcp-for-debugging.md): we still write no debugger of our
  own, but EmbeddedRig now calls embedded-debugger-mcp itself instead of only standing next to it.

## Context

Under 0003, embedded-debugger-mcp runs next to EmbeddedRig as a second MCP server, and only an
agent talks to it. EmbeddedRig never calls it. The two are linked in three places: `target_describe`
names each core's GDB address and ELF, `embeddedrig hold` keeps the target's lease while the debugger
runs, and the bench OpenOCD's `bench_gdb_attached` makes our flashing wait. That leaves gaps:

- **Only agents can debug.** A bench suite in pytest or a script through the CLI can't halt a core,
  read a variable or check a fault after a scenario. End-to-end and regression tests have to reach
  debugging from every access point, like flashing and the update.
- **Not in the journal**, so a debugging session doesn't show up in the pytest export.
- **Coarse arbitration:** the lease is held for the life of the debugger process, and an agent that
  starts it without `hold` bypasses the lease.
- **Its own safety switches** (its config), not our dangerous-operation gating.
- **Two servers to wire up**, and the agent copies the GDB address and ELF from one to the other.
- **A leftover interface:** `Debugger` in `bench/capabilities/debug.py` (halt, resume, memory,
  registers) is implemented only by the `dummy` backend.

## Decision

embedded-debugger-mcp becomes the **backend of the `debug` capability**, as OpenOCD is one for
`flash`. The debugging itself stays in its code. We only map a few operations onto its tools.

### Where it lives

The submodule stays an external program in `third_party/`, like Renode and OpenOCD, and nothing
imports it. What calls it follows the layers and their folders:

| Layer | Folder | Part |
|---|---|---|
| Front ends | `frontends/mcp_server/tools/debug.py`, `frontends/cli/`, `frontends/pytest_plugin/` | MCP tools `debug_*`, `embeddedrig debug`, `target.debug()` |
| Core | `core/debug.py`, called from `core/lab.py` | debug sessions and modes, operations, leases, journal, safety |
| Bench capabilities | `bench/capabilities/debug.py` | the `Debugger` interface, session-based |
| Backend (top of the submodule) | `bench/backends/embedded_debugger_mcp/` | starts the binary, calls its MCP tools, parses their results; entry point `embedded-debugger-mcp` |
| External | `third_party/embedded-debugger-mcp` | the debugger, built with `cargo`; our fork's plain-GDB backend |
| Bottom of the submodule | `profiles/targets/*` (`gdb`, one per core); the bench (OpenOCD's GDB ports, Renode's GDB server) | where it connects: configuration, no code |
| Tests | `testing/fake_embedded_debugger_mcp.py` | a stand-in with its tool names and result texts |

The top side is the one wrapper, and all knowledge of its tools and their texts lives there.
The bottom side is configuration we already own: the profile's `gdb` block, which the backend
passes to its `connect`, and the GDB servers the bench runs. Its own config file (the safety
switches) is written by the backend for each session from the target's `safety`, so there is one
source of truth.

### Operations

- **Backend:** starts the binary as a child process and speaks MCP to it over stdio as a client.
  It connects the debugger to the core's GDB server with the debugger's plain-GDB backend. That
  covers the bench OpenOCD (a port per core) and Renode. `check_available` says when the binary
  is missing; not `REQUIRES_EXE`, as the profile's `exe` may name it by its path.
- **A debug session** is a resource session in the core: one child process per target and core,
  held by the lease holder until it detaches or the lease goes. While it is attached, the Lab
  refuses `flash`, `reset` and `power` on the target, with a hint to detach first. Attaching
  halts the core, which is the bench OpenOCD's attach event.
- **Core operations** (`Lab`), each journaled, in two steps:
  1. What tests need first:
     - `debug_attach` and `debug_detach`, with `core` for a dual-core part
     - `debug_status` (state, PC, SP, LR, symbolized with the ELF tools)
     - `debug_halt`, `debug_resume`
     - `debug_registers`, `debug_read_memory`
     - `debug_fault` (its `diagnose_fault` and `unwind_exception`, with the profile's ELF)
     - `debug_call`: any other of its tools by name, forwarded in the session (below)
     - the mode switch
  2. Then `debug_step` and `debug_breakpoint` (set, clear, list), and `debug_wait` for a hit
     (built: `976cf7f`, `7282a63`, checked on the firmware in Renode `39e1370`). A breakpoint
     goes at an address or a symbol of the core's ELF: `FILE:SYMBOL` picks a static function
     that several files define (the dummy firmware has two `handler`s), as GDB's `break
     FILE:FUNCTION`, and `+OFFSET` goes into one. The session lists the breakpoints it set;
     detaching clears them. Setting, clearing and stepping need the core halted. A GDB server
     reports a stop only when it is asked next, so `debug_wait` asks every 0.1 s until the core
     halts or its timeout ends (`timeout`).

  Writing memory is a dangerous operation, refused unless the target's safety allows it. Not
  through it: flashing (ours) and RTT, which it does only over probe-rs. Stepping and
  breakpoints are run control, like halting, and not gated: a breakpoint is a hardware
  breakpoint, one of the core's comparators (Cortex-M's FPB), which writes neither memory nor
  flash. A software breakpoint would patch the code in memory and so need `debug.write_memory`;
  the backend never asks for one, and the fork implements only hardware breakpoints.
- **Every call goes through the layers.** No agent connects to embedded-debugger-mcp itself.
  For what the core doesn't map, `debug_call` forwards one of its tools by name, with its
  arguments, inside the attached session: under the lease, journaled, and gated. Tools that
  write memory, flash or erase are refused unless the target's safety allows them. Connecting,
  disconnecting and listing probes stay the session's own business. The backend keeps that
  classification of its tools in one place.
- **Front ends:**
  - MCP: tools `debug_*`, with the session kept across calls.
  - pytest: `target.debug(core=...)`, a context manager with the same operations.
  - CLI: `embeddedrig debug TARGET [--core C] STEP ...`, which runs its steps in one session, for
    example `status regs fault`. A CLI process ends after each command, and a detach resumes the
    core. For the same reason `embeddedrig debug-mode TARGET direct` holds direct mode while a
    command runs (`-- COMMAND`) or until Ctrl-C.

### Mode switch

A target's debug access is in one of two modes, switched at run time: `debug_mode` (MCP),
`embeddedrig debug-mode` (CLI). `target_describe` shows the current mode.

- **`managed`** (the default): EmbeddedRig's own debug operations, through the backend, journaled
  and gated.
- **`direct`**: for a debugger outside EmbeddedRig, such as the IDE's GDB. EmbeddedRig drops its
  session and keeps the target's lease for whoever switched, so the core's GDB port is free.
  EmbeddedRig's debug operations, flashing, reset and power stay refused until the holder
  switches back or the lease ends; the idle timeout doesn't end it, as nothing runs through
  EmbeddedRig meanwhile. Agents don't need it: they debug through the layers.

OpenOCD allows one GDB connection per core, so the modes exclude each other anyway. The
bench's Logic 2 switches between its server and its UI the same way.
`embeddedrig hold TARGET -- COMMAND` stays for tools that aren't MCP clients.

## Testing

From every access point:

- **Default suite:** the fake, like `fake_uhubctl`. One scenario runs through MCP, the CLI and
  pytest: attach, status, registers, memory, a fault, a tool through `debug_call`, detach; a
  write through `debug_call` is refused. It also covers the mode switch
  (direct holds the lease and refuses flashing; back to managed), the lease, the journal and its
  export, flashing refused while attached, and the binary missing. A second one, run control,
  runs through all three too: a breakpoint, resume, the hit (written into the fake's state: the
  fake executes nothing), wait, a step, clear; a running core refuses steps and breakpoints,
  and a wait times out. With the release ELF, breakpoints go at symbols.
- **`renode`:** the real binary against the dummy firmware's GDB server in Renode: attach; the PC
  resolves to a symbol in the release ELF; read the firmware's version string from memory;
  resume; the REST API still answers; detach. Step 2: a breakpoint on rest.c's REST handler,
  which a request hits; a step stays in the handler, and the request gets its answer once the
  breakpoint is cleared and the core runs.
- **`hardware`:** status, registers and memory on both cores of the CAN sniffer, read-only, with
  the user's OK.

## Consequences

- 0003's "no change to the layering or the MCP tools of EmbeddedRig" no longer holds. The
  `Debugger` interface becomes session-based, and the `dummy` backend's stub goes with M8.
- **Its result texts become a contract.** Its tools answer in text for humans, which the backend
  parses, pinned to the submodule's version. The fake and the `renode` test catch a change.
  Structured results (MCP `structuredContent`) in the fork, and from there upstream, would make
  this robust.
- **Registers are PC, SP and LR** for now: the fork has no tool that reads the register file,
  and `diagnose_fault` reads those three. A register tool in the fork would give the rest.
- **The binary has to be on the host.** The bench host's image has it. On a Mac, `cargo build`
  runs in `third_party/embedded-debugger-mcp`, with its target dir outside the synced folder.
- **The MCP client is async**, and the backends are sync. The backend runs the client on its own
  event loop thread, which is new in this codebase.
- **Our tool names are our own**, so an agent sees one server and one naming scheme;
  `debug_call` reaches the rest of its tools under theirs.
- **The diagram loses the agent's own path to the debugger** once step 1 is in: every call then
  runs through the front ends, the core and the backend.
