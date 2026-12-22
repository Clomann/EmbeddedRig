# 0002: Renode as a virtual bench

- Status: proposed
- Date: 2026-12-22

## Context

Bench tests need the hardware, and the hardware isn't always there: away from the lab, in CI,
or while the board runs something else. The dummy device simulator doesn't help there. It
replaces the firmware with a stand-in and is EmbeddedMCP's own regression bench, which stays
minimal on purpose.

[Renode](https://github.com/renode/renode) (MIT) simulates whole MCUs and runs the **real
firmware binaries**: bootloader, application, update path. A target in Renode would be a
second bench for the same firmware, next to the hardware bench:

- development without hardware
- CI on every change: the same bench suite as on hardware, before anything is flashed
- A/B: the same suite on hardware and in Renode, to see where the model differs from the board

A simulation does not replace the final run on hardware. Timing, the real PHY and SD-card
quirks only show on the board; the firmware's README warns about cheap SD cards over SPI, for
example.

## What Renode offers for the CAN sniffer

Checked against Renode's `platforms/cpus/stm32h7.repl` and `stm32h747.repl`, and against the
sniffer's sources (read only):

| Firmware needs (CM7) | Renode's STM32H7 model | Status |
|---|---|---|
| Cortex-M7, MPU, caches | `CPU.CortexM`; caches are not modelled (no harm) | ok |
| Flash, flash controller (MCUboot, IAP writes) | `STM32H7_FlashController`, two flash banks | ok; IAP erase and write to verify |
| Ethernet + lwIP (REST API, IAP) | `SynopsysDWCEthernetQualityOfService` + PHY | ok; host access through a TAP device |
| FDCAN1/2 | `CAN.MCAN` + message RAM | ok; frames from the host through the SocketCAN bridge (Linux) |
| SD card over **SPI1** | only `spi4` is in the platform; `SD.SDCard` has a `spiMode` | **gap**: add `spi1` and an SD card in SPI mode to the board file; SPI mode is barely documented |
| RCC: PLL2 ready, SPI1/4 clock from PLL2 (checked at boot, `Error_Handler` otherwise) | `STM32H7_RCC` | to verify |
| CM7 waits for the **CM4** to enter stop mode (`RCC_FLAG_D2CKRDY`, `Error_Handler` on timeout) | single core only: no CM4 | **gap**: make the flag read as "CM4 stopped" in the platform script, without changing the firmware |
| CM4 app (SPI4 slave) | not modelled | out of scope: the sniffer's features run on the CM7 |
| HSEM, DMA, DMAMUX, CRC, RNG, timers, USARTs | modelled | ok |

The platform files are target-specific and belong in the firmware project (like its bench
suite), e.g. `tests/renode/can-sniffer.repl` and `.resc`. EmbeddedMCP stays generic.

## What would change in EmbeddedMCP

| Where | Change | Size |
|---|---|---|
| `bench/backends/renode/` (new) | Backend talking to a running Renode's monitor over TCP (`renode --port`). Provides **flash** (`sysbus LoadBinary`/`LoadELF`), **reset** (`machine Reset`), **power** (start/pause) and **debug** (`machine StartGdbServer`), plus the **console** through a UART socket terminal. Starting Renode is the deployment's job, as with OpenOCD. | ~250 lines |
| serial backend and transport | Open ports with `serial.serial_for_url` instead of `serial.Serial`, so `socket://host:port` reaches a Renode UART (and later an OpenOCD RTT server) without a new transport | ~4 lines |
| HTTP transport | none: the REST API is reached through the TAP address | — |
| capability for CAN (later) | inject and read frames, for tests of the sniffer's core function. In Renode through vcan; on hardware through a USB-CAN adapter | later, own decision |
| profiles | bench `renode` (monitor, GDB and UART ports); the firmware project adds a target such as `can-sniffer-renode` that names its platform script | config |
| tests | one scenario marked `renode`, skipped by default like `hardware`, against a small public Cortex-M demo | 1 test |
| A/B | `test_run` on `can-sniffer` and `can-sniffer-renode` and compare: no new code, the same suite | — |

No change to the core, the MCP tools or the layering: the backend is one more plugin, and it
reaches Renode by host and port as [0001](0001-no-jumpstarter-for-now.md) asks.

The dummy simulator stays as it is. Renode doesn't replace it: the simulator runs in
milliseconds with no dependency, Renode needs a .NET runtime and a firmware build.

## Deployment

- **Linux only for the full bench:** TAP (Ethernet) and SocketCAN don't work on macOS. On a Mac,
  console and GDB work, the REST API doesn't.
- **Home lab:** a `renode` service from the `antmicro/renode` image, headless (`--disable-xwt`).
  It needs `NET_ADMIN` for its TAP device and a vcan interface on the host, created by Ansible
  like the udev rule. Images come from `/workspace`, as for the hardware.
- **CI:** the same container. Images about 1 GB.

## Risks

- **Bringing up the platform is the main work**, and only the spike shows how much: the CM4
  handshake, SPI1 + SD card, the clocks. It costs days, and could need a small Renode peripheral
  in Python or C#.
- **Virtual time:** Renode runs slower or faster than real time. Timeouts in profiles and bench
  tests may need a factor per bench.
- **Model fidelity:** the CAN model has no arbitration, ACK or error frames; IDs were
  byte-swapped through the SocketCAN bridge in 1.15.1 (issue #641); frames can get lost while
  the simulation is paused (issue #997).

## Next step

A spike, outside both repos: boot the sniffer's bootloader and app in Renode on Linux, until
the REST API answers `get_version` through the TAP. That settles the gaps above. Then decide: accepted
or not.
