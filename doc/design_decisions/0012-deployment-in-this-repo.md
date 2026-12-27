# 0012: The bench deployment is part of this repo

- Status: accepted
- Date: 2026-12-27
- Changed by: [0013](0013-tool-hosts.md) (a toolchain gets a container of its own; copying
  `/opt/embeddedrig` into its image still works)

## Context

A shared bench runs as containers: EmbeddedRig, and next to it the programs that own the hardware
(OpenOCD, Logic 2) or replace it (Renode). Until now their container files lived in the private
repo of the one host that runs them, which built EmbeddedRig into a wheel. That had three costs:

- Nobody else could run a shared bench without writing those files again. They hold what we learned
  the hard way: how OpenOCD resets both cores of an STM32H7, how it reports an attached
  debugger, how Renode gets a network device without root.
- Both sides of one contract were in different repos, e.g. the variable `::bench_gdb_attached` that
  `bench.cfg` sets and the `openocd` backend reads. No test covered them together.
- The host's repo held copies of this repo's profiles.

## Decision

- **`deploy/` holds the general part**: a container file for each service, `compose.yml` for the
  simulated bench, and `compose.hardware.yml` on top of it for a real board. The simulated bench
  starts with one command, without hardware or settings.
- **What belongs to one bench stays out**: its profiles, serial numbers, addresses and toolchain come
  from the bench's own repo or folder, by variables and mounts.
- **The dependency points here.** A host's own deployment uses this repo's files (Compose's
  `extends`, or the images), and this repo knows nothing of it.
- **Everything of EmbeddedRig is in `/opt/embeddedrig`** in the image: Python environment, debugger and
  the simulated bench's profiles. An image with a toolchain copies that one folder. We don't
  offer our image as a base for toolchains: they are big and change rarely, EmbeddedRig is small and
  changes often, so EmbeddedRig has to be the last layer.
- **Profiles come from several folders**, searched like `PATH`: the bench's own first, then the
  shipped ones.
- **CI starts the simulated bench** and runs `deploy/smoke-test.sh` against it: flash, console, REST,
  debugger, and MCP over the published port. It also loads OpenOCD's configuration for one and for
  two cores, which needs no probe.

## Not included

- **A toolchain in the image.** Which one, and its licence, is the user's business.
- **Published images.** They come with the first release. The Logic 2 image will not be published,
  and neither will the driver extra `saleae` be in a published image as long as its package brings Saleae's
  server: both hold Saleae's software, whose licence we have not cleared.
- **Preparing the host** (udev rules, power switching of a USB hub, restarts after a replug). The
  README names the udev rule; the rest differs from host to host.

## Limits

- Taking over `/opt/embeddedrig` needs Ubuntu 24.04 and its Python 3.12 in the other image: a Python
  environment is tied to the interpreter it was made with.
- The hardware services are tried on one bench only (STM32H745, ST-LINK, Saleae). CI covers their
  configuration, not their work.
