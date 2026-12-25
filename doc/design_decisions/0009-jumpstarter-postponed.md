# 0009: Postpone Jumpstarter

- Status: accepted (postponed, not rejected)
- Date: 2026-12-25
- Replaces the part of [decision 0001](0001-no-jumpstarter-for-now.md) about Jumpstarter. Its
  diagram of an architecture on top of Jumpstarter is still valid.

## Context

[Jumpstarter](https://github.com/jumpstarter-dev/jumpstarter) (Apache-2.0) is a framework for tests
with hardware in the loop. An exporter on the bench host offers the instruments, and clients use
them over gRPC. It has existed since June 2024 and has had 65 contributors. The current stable
version is 0.9.0, with 0.10 in preparation.

Decision 0001 named it the preferred option once we need more than our own bench layer. We now
integrate labgrid ([decision 0008](0008-labgrid-for-bench-drivers.md)), so Jumpstarter needed a
fresh look. This time we also tried it.

## What we tried

Version 0.9.0 on a Mac, without real hardware: a simulated power switch and a virtual CAN bus.

| Trial | Result |
|---|---|
| Local mode, switching the power from its shell | works |
| MCP server with the current MCP SDK (2.x) | doesn't start: 0.9.0 doesn't limit the SDK version and uses a class that 2.x removed. Fixed on the main branch. |
| MCP server with MCP SDK 1.30 | starts with 12 tools, but listing and connecting to exporters fail with "No jumpstarter client config found", also inside a local exporter's shell |
| CAN, one frame per call through gRPC | about 340 frames/s; 2.5 ms per frame in the median, 8.7 ms at the 99th percentile |
| CAN, 1000 frames at 2 ms spacing | falls behind, by 308 ms in the median and 824 ms at the 99th percentile |

Not tried: the controller, a lease between two users, real hardware.

## Decision

We don't use Jumpstarter now. It stays the first candidate to compare with if one of the reasons
under [Revisit when](#revisit-when) comes up. We don't build an adapter for it in advance.

## Reasons

- **Its main strength solves a problem we don't have.** Jumpstarter is for sharing boards between
  people, hosts and CI. We have one bench and one process that owns it.
- **MCP and leases need the controller.** It runs on Kubernetes, or as an experimental image that
  takes over a whole machine (4 GB RAM, 40 GB disk). Without it, a direct connection has no lease;
  the documentation says that only one client should connect at a time.
- **The drivers we need most are missing.** We found none for an OpenOCD that is already running,
  Saleae Logic 2 or an oscilloscope over SCPI. An issue asking for OpenOCD (#77) was closed as not
  planned; the new Zephyr driver can run it as a flash command, which starts one per flash. We
  would write the same drivers as for labgrid, plus the layer around them.
- **Single CAN frames through gRPC are too slow for load tests.** The CAN sniffer's soak test runs
  at 30,000 to 40,000 frames/s. Jumpstarter can send periodic frames on the exporter's side, which
  avoids the round trip, but frame by frame control from a test doesn't get near that rate.
  python-can on the bench host has no such round trip.
- **It is still changing.** The version is below 1.0, and the MCP server of the stable release
  doesn't start with current dependencies.
- **One bench framework at a time.** labgrid is older, runs as a library without a service, and has
  the serial, power and VISA drivers we need next.

## What speaks for Jumpstarter

These are the reasons to postpone rather than reject it:

- **Automotive protocols:** drivers for CAN, UDS, DoIP, XCP, SOME/IP, OBD and more. labgrid has none
  of them.
- **Remote use is built in:** the same test runs against a local or a remote bench.
- **Drivers for Renode and probe-rs.**
- **Open to outside work:** of 15 closed outside pull requests we looked at, 12 were merged, after
  3 days in the median.
- **Its license** (Apache-2.0) is the same as ours.

## Consequences

- The rules that kept a later move cheap stay in force:
  - Reach tools that run as a service by host and port.
  - Keep lease logic in `core/leases.py`.
  - Don't build a coordinator of our own across machines.
- Our CAN driver uses python-can. Jumpstarter's CAN driver builds on python-can too, so test code
  that uses its interface could move later.
- Our bench drivers are written for labgrid. A later move to Jumpstarter would need a wrapper per
  driver.

## Revisit when

- Several bench hosts, several people or CI runners share the boards. Then compare Jumpstarter's
  controller with labgrid's coordinator.
- A project needs diagnostics such as UDS, DoIP or XCP. Try its drivers alone first; they are Python
  packages.
- A client already uses Jumpstarter.
- Its MCP server works without a controller, and version 1.0 is out.
