# 0010: Don't adopt LAVA

- Status: accepted
- Date: 2026-12-25
- Replaces the part of [decision 0001](0001-no-jumpstarter-for-now.md) about LAVA, which called it a
  tool "for Linux devices". That was too short: LAVA also supports microcontrollers.

## Context

[LAVA](https://docs.lavasoftware.org/) (GPL-2.0-or-later, by Linaro) runs automated tests on real
boards. A user submits a job in YAML. The server queues it, picks a free board, and a worker next to
that board deploys the image, boots it and reads the results. It is widely used for testing
kernels on many boards.

The question was whether to continue EmbeddedRig or to adopt and adapt LAVA instead. The
answer rests on LAVA's documentation and source code. **We didn't install or run it.**

## Comparison

| | LAVA | EmbeddedRig |
|---|---|---|
| Purpose | Run queued jobs on a farm of boards, unattended | Work with one board, step by step or as a test |
| Way of working | Submit a job, wait, read the log | Call a tool, see the result, decide what to do next |
| Microcontrollers | Yes: OpenOCD, J-Link, pyOCD, CMSIS-DAP, DFU. About 510 device types in total, several STM32 boards among them; we found none with an STM32H7. | Any board with a profile |
| OpenOCD | Starts its own for each flash | Shares one running server with the debugger |
| Tests | Reads results from the serial output, or sends commands and checks the answers | pytest with the device's REST API, console, signals and debugger |
| Device API and software update | Nothing built in; a job could run a script | Built in |
| Logic analyzer, oscilloscope, Renode | None found | Logic analyzer and Renode; oscilloscope planned |
| Debugging | None interactive found; a job can load and start a program through GDB | Interactive, through embedded-debugger-mcp |
| Agents (MCP) | `lavacli mcp` for jobs, logs and devices; a community server, lava-mcp, adds board sessions and a serial console | 44 tools for the bench and the device |
| Users, queue, history, web interface | Yes, mature | Leases, a journal and a small control panel |
| Setup | Server with PostgreSQL, scheduler and workers; at least 4 GB RAM and about 80 GB of disk advised | One process on the bench host |
| License | GPL-2.0-or-later | Apache-2.0 |

## Decision

We continue EmbeddedRig and don't adopt LAVA, neither as a base to adapt nor as a backend.

## Reasons

- **It solves a different problem.** LAVA answers "run this job on some free board and keep the
  result". We need "flash this, see what happens, measure, look into the debugger, try again". A
  queue between each step and its result would slow down exactly that loop.
- **Most of what we use would be missing.** Device API, software updates, signal measurements,
  interactive debugging and Renode would all have to be built into LAVA or run beside it.
- **It would compete for the debug probe.** LAVA starts its own OpenOCD per flash. On our bench one
  OpenOCD runs all the time and owns the probe, so that flashing and debugging can share it.
- **Adapting it is a large job.** It has about 124,000 lines of Python and is built around its
  server, database and scheduler. We would carry a fork, or have to convince upstream of a use it
  isn't made for.
- **Its operating cost doesn't pay off for one bench.** Server, database, workers and device
  templates are worth it for many boards and users.
- **The license narrows reuse.** Code taken from LAVA would bring the GPL into an Apache-2.0
  project. Running it as a separate service wouldn't.

## What LAVA does better

- Many boards, users and priorities, with a queue that runs unattended.
- A history of results over months, with a web interface and an API.
- Boards that run Linux: bootloaders, network boot and root file systems for hundreds of types.
- **Health checks:** it tests each board regularly and takes a broken one out of service.
- **Clear blame:** a job that fails because of the lab is reported differently from a failed test.

## Ideas to take over

- **A health check per target:** a short suite that shows the bench itself is fine, run before a
  long test or on a schedule. The planned smoke test on the real board (decision 0008) is a start.
- **Bench failure or test failure:** `test_run` could report an unreachable probe or a missing
  port as a bench problem instead of a failed test. Our error codes already carry the difference.

Neither is planned yet.

## Consequences

- EmbeddedRig won't grow a job queue, user management or a result database. If we need them, that is
  the moment to look at LAVA again, not to build them.
- Bench suites stay plain pytest. If a farm comes, a LAVA job could run the same suites in a
  container on the worker. We haven't tried this.

## Revisit when

- Boards are shared as a farm, with unattended queues and results kept over time.
- A target runs embedded Linux and has to be tested from the bootloader up.
- A client already runs LAVA. Then the likely way is a LAVA job that calls our pytest suites, not a
  replacement for EmbeddedRig.
