# 0002: Renode as a virtual bench

- Status: proposed
- Date: 2026-12-22

## Context

Bench tests need the hardware, and the hardware isn't always there: away from the lab, in CI,
or while the board runs something else. The dummy device simulator doesn't help there. It
replaces the firmware with a stand-in and is EmbeddedRig's own regression bench, which stays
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
suite), e.g. `tests/renode/can-sniffer.repl` and `.resc`. EmbeddedRig stays generic.

## What would change in EmbeddedRig

| Where | Change | Size |
|---|---|---|
| `bench/backends/renode/` (new) | Backend talking to a running Renode's monitor over TCP (`renode --port`). Provides **flash** (`sysbus LoadBinary`/`LoadELF`), **reset** (`machine Reset`), **power** (start/pause) and **debug** (`machine StartGdbServer`), plus the **console** through a UART socket terminal. Starting Renode is the deployment's job, as with OpenOCD. | ~250 lines |
| serial backend and transport | Open ports with `serial.serial_for_url` instead of `serial.Serial`, so `socket://host:port` reaches a Renode UART (and later an OpenOCD RTT server) without a new transport | ~4 lines |
| HTTP transport | none: the REST API is reached through the TAP address | — |
| capability for CAN (later) | inject and read frames, for tests of the sniffer's core function. In Renode through vcan; on hardware through a USB-CAN adapter | later, own decision |
| profiles | bench `renode` (monitor, GDB and UART ports); the firmware project adds a target such as `can-sniffer-renode` that names its platform script | config |
| tests | scenarios marked `renode`, skipped by default like `hardware`, against Zephyr's `shell_module`, later against the dummy firmware (see below) | a few tests |
| A/B | `test_run` on `can-sniffer` and `can-sniffer-renode` and compare: no new code, the same suite | — |

No change to the core, the MCP tools or the layering: the backend is one more plugin, and it
reaches Renode by host and port as [0001](0001-no-jumpstarter-for-now.md) asks.

## A dummy firmware in Renode as EmbeddedRig's own regression bench

Today the dummy device simulator, a Python process, stands in for a device. It fakes the
probe side: the `dummy` backends pretend to flash and reset. A **dummy firmware** running in
Renode would take its place. It is a real image, so every scenario goes through the real
backends and transports: flash, reset, GDB, console, REST and the update.

Its only job is to exercise EmbeddedRig. It doesn't need to resemble any product; the REST
endpoints and the update flow keep the generic shape the dummy profiles already describe.

**Built with Zephyr.** Zephyr already has what the firmware needs: the Ethernet driver and
TCP/IP stack for the boards Renode models, an HTTP server, the shell, flash access and MCUboot.
Renode tests Zephyr on its models in its own CI. A custom bare-metal app would be smaller to
build, but Ethernet and TCP/IP are most of the work, and that would mean writing and debugging a
MAC driver against Renode's model. The firmware's own code stays small (~500–700 lines):

- text commands: a few shell commands
- REST/JSON: Zephyr's HTTP server with the dummy API's endpoints
- update: upload, verify and activate through the flash API and MCUboot
- PWM: one timer output, for the logic analyzer scenarios

The firmware lives in its own repo, EmbeddedMCP-Renode-Dummy-Firmware (Apache-2.0, like
Zephyr), not in this one and not as a submodule. Its CI builds it and publishes releases; tests
here pin a release by URL and sha256, as `test_renode.py` pins Zephyr's `shell_module`. A
firmware change reaches EmbeddedRig as a pin bump, and two releases make an A/B pair. Only
someone changing the firmware needs the Zephyr toolchain. The board is Zephyr's `nucleo_f429zi`
on Renode's `stm32f4_discovery-kit` platform, which has an Ethernet MAC and a flash controller.

The firmware stays as simple as the Python simulator. Faults still come from outside, and
Renode is good at that: pause the CPU, cut the network, corrupt flash through the monitor.

| | Python simulator today | Dummy firmware in Renode |
|---|---|---|
| Probe side (flash, reset, GDB, console) | faked by the `dummy` backends | real, through the `renode` backend |
| Text commands, REST, update | Python stand-ins | real firmware |
| Faults | from outside the process | from outside, through Renode's monitor |
| Speed | milliseconds | seconds per boot; one instance per test session, reset between tests |
| Dependencies | Python only | Renode (.NET); on macOS probably in a Linux container for TAP |

**In stages**, so the fast default run stays until the replacement has shown it works:

1. `renode` backend, checked against Zephyr's public `shell_module` from Renode's
   [Zephyr dashboard](https://zephyr-dashboard.renode.io/): flash, reset, console, text
   commands, GDB.
2. The dummy firmware with REST and the update, running in Renode on Linux and on the Mac.
3. If the run is fast enough on both, the integration scenarios move to it and the Python
   simulator and the `dummy` backends are deleted. Until then they stay as they are.

## Deployment

- **Linux only for the full bench:** TAP (Ethernet) and SocketCAN don't work on macOS. On a Mac,
  console and GDB work natively; for REST, Renode probably has to run in a Linux container with
  the port forwarded (to verify in the spike).
- **Bench host:** a `renode` service from the `antmicro/renode` image, headless (`--disable-xwt`).
  Its entrypoint needs `NET_ADMIN` and `/dev/net/tun` to create the TAP device; Renode itself
  runs without them (see the spike results). CAN needs a vcan interface on the host.
  Images come from `/workspace`, as for the hardware.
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

## Spike results

**Stage 1 (2026-12-22):** the `renode` backend flashes, resets and halts Zephyr's `shell_module`
in Renode 1.16.1 on a Linux server; console and text commands go over a UART socket
terminal (`socket://`). A boot from a fresh Renode takes about 9 s in the test, a run on an
existing machine about 3 s. Not yet checked: GDB, and Renode on the Mac.

**Ethernet from a container (2026-12-22):** Zephyr's `echo_server` (Renode's own test image for
`nucleo_f429zi`, platform `stm32f4_discovery-kit`, which has an Ethernet MAC) answered TCP from
another container on the lab network, in about 30 ms:

- The container starts as root with `NET_ADMIN` and `/dev/net/tun`, creates `tap0` owned by the
  Renode user (`ip tuntap add dev tap0 mode tap user developer`) and gives it the host side of
  the firmware's subnet. Renode then runs as that user without privileges:
  `emulation CreateTap "tap0" "tap"` attaches to the existing device.
- Other containers reach the firmware through a port forward in the Renode container (`socat`
  from the container's lab address to the firmware's address). The client, e.g. `embeddedrig`,
  needs no privileges and no route; the REST base URL is `http://renode:PORT`.
- The `antmicro/renode` image has neither `iproute2` nor `socat`, so the service needs a small
  derived image.

This board is the candidate for the dummy firmware: Zephyr supports it with Ethernet, and Renode
tests that combination.

**Stage 2, step 1: the dummy firmware's UARTs (2026-12-23):** the firmware (Zephyr v4.5.1,
`nucleo_f429zi`) answers the console and the text-command test API in Renode 1.16.1. The target
`dummy-firmware-renode` builds its machine from the profile's `setup` alone (no script), and
`test_dummy_firmware.py` runs one scenario on it and on the Python simulator with the same
results: banner, console commands, `get_version`, `get_status`, `set_mode`, measurement events
and error replies. About 18 s from a fresh Renode, 7 s on an existing machine. Found on the way:

- Renode's STM32F4 platform clocks SysTick at 72 MHz, Zephyr's board at 168 MHz, so every
  Zephyr timeout took 2.33 times as long in virtual time. The machine overrides the NVIC's
  `systickFrequency`; setting the `Frequency` property alone is undone by every reset.
- Right after a reset Renode's virtual time runs at about a third of the wall clock for a few
  seconds (translation warms up), then close to real time. Tests wait for device-timed things
  (events) with a deadline, not a fixed sleep.

**Stage 2, step 2: REST over Ethernet (2026-12-23):** the firmware answers the dummy device's
REST API with Zephyr's HTTP server on 192.0.2.1:80; Renode connects its MAC through a switch to
the host's TAP device `tap0` (192.0.2.2/24), and the bench reaches it through a port forward on
Renode's host (`dut-net`). The A/B scenario now also covers REST:
the operations, health, and the error replies for invalid modes and unknown paths and methods,
with the same results on both targets (3 of 3 runs, about 32 s with the shell module test).
Found on the way:

- Renode 1.16.1's Synopsys Ethernet MAC model raises its interrupt after the DMA is started even
  while no DMA interrupt is enabled. Zephyr's STM32 driver (HAL API V2) starts the DMA before it
  enables the interrupts, so its ISR finds no cause to clear and runs forever; virtual time
  nearly stops. Zephyr's own `echo_server` hangs the same way. The machine's setup adds a
  watchpoint hook on MACSR, which the ISR reads first, that lowers the line unless an enabled
  DMA status bit is pending. Worth reporting to Renode.
- The firmware's and the simulator's REST errors differ in two places the scenario leaves out:
  for a body that isn't JSON the simulator returns Python's parser message, and it doesn't
  answer an unknown POST when the client asks for `Connection: close` (urllib does).
- Zephyr's HTTP server sends every dynamic response chunked, a 204 too; clients don't mind.

**Stage 2, step 3: the update with MCUboot (2026-12-23):** the firmware (v0.2.0) boots through
MCUboot (overwrite-only, its default key) and updates itself over REST with the simulator's
endpoints: the signed image streams into the secondary slot, the firmware checks MCUboot's magic,
the sizes and the SHA-256 TLV, and after `apply` MCUboot copies the image and the new version
answers. The `renode` backend now also flashes HEX files (MCUboot merged with the application).
`test_dummy_firmware.py` runs one update scenario on both targets with the same results: a
corrupted image fails at verify, the device refuses while it measures, the update from A to B
passes every phase, and B stays after a reset. About 13 s for both targets (3 of 3 runs, Renode
1.16.1 in Docker on an idle 4-core host; the upload of 120 KB takes about 3 s, MCUboot's copy
and the boot about 5 s). Found on the way:

- After a reset Renode's Cortex-M reads its vector table at address 0, where the STM32F4
  platform has no memory. An ELF image works only because Renode guesses the vector table from
  the ELF it loads, which is why the backend reloads an ELF on every reset. A HEX image is written
  once and stays, like a real flash, so an installed update survives the next reset; the
  firmware's machine maps the flash at 0 as well, as the board does when it boots from flash.
- Renode's STM32F4 flash controller erases and programs as Zephyr's driver expects, but each
  program operation costs a few register accesses. With the SoC default of byte writes, on the
  busy server, the upload and MCUboot's copy took about a minute each; the firmware programs
  words instead (four times fewer operations).
- The firmware is down for only a few seconds after `apply`. With the REST interface's retry, a
  request that timed out was repeated after the new version was up, so the update's reconnect
  never saw the device go down; the target's REST interface has no retries.
- The pinned release (v0.1.1) predates MCUboot, so until v0.2.0 is released and pinned the update
  scenario takes a local build, and the profile takes that build's Renode script
  (`DUMMY_FIRMWARE_RESC`).

**Stage 2: power cuts during the update (2026-12-24):** the target's `power` (decision 0004)
cuts the firmware off during its update, in `test_dummy_firmware.py`, with the pinned release and
from A to B. Cut during the upload, the update fails in its upload (`device not reachable`),
MCUboot boots the old version (swap type none: no upgrade was requested), the update state, which
is in RAM, is clean, and the next update succeeds. Cut while MCUboot copies the image after
`apply`, the next boot finds the upgrade still pending (swap type perm), erases the primary slot
and copies again, and the new version comes up; the update, whose reconnect waits, succeeds, and
the boot after it copies nothing. That is MCUboot's overwrite-only mode as built (`boot_copy_image`
in MCUboot 2.5.2, Zephyr v4.5.1's pin, with `MCUBOOT_OVERWRITE_ONLY_FAST`): the secondary slot
keeps the image and its trailer until the copy is done, and only then are they erased. About
15 to 25 s per scenario in Docker on the Mac. Found on the way:

- Renode 1.16.1's Ethernet MAC model (`SynopsysEthernetMAC`) keeps its DMA status, its interrupt
  line and its queue of received frames across a reset, the DMA's software reset included. A cut
  while a received frame waited for the driver (2 of 6 cuts during the upload) left the receive
  status set: the MAC queued every later frame, the interrupt controller, being reset, never saw
  the line rise again, and the firmware stayed off the network until its machine was created
  again. The target profile's setup adds a hook that clears the status when the driver resets
  the DMA (12 of 12 cuts then). Since v0.3.0 the hook is in the firmware's Renode script, next to
  the MACSR hook, and the profile no longer adds it; worth reporting to Renode.
- Renode keeps the machines of one emulation in step. The monitor's `pause` and `start` act on
  all of them, and a machine paused on its own (`machine Pause`) holds the others' virtual time
  as well. In a Renode shared by several targets, a power cut on one stops them all until it is
  on again, and a flash or reset of another target (`start`) runs a machine that is off.
  Settled in stage 3 (`ec16c45`, below): power off halts the machine's CPUs instead.
- Renode's STM32F4 flash controller gives sector 4 16 KB and sector 5 64 KB (the chip has 64 and
  128 KB). A write stores the value as written, where the chip can only clear bits, and flash
  never written reads 0, not the erased 0xFF. So MCUboot's erase of slot 0's first sector leaves
  its upper half as it was, and a cut during the copy leaves the old image there instead of
  erased flash. MCUboot's recovery doesn't depend on that (it erases and copies again), but in
  Renode flash programmed without an erase goes unnoticed.

**Stage 3 gate: measured (2026-12-24).** Measurements only; whether stage 3 goes ahead is
still open. Renode 1.16.1 in Docker with the pinned release v0.2.0. On a Mac (2 cores,
Docker Desktop) pytest ran on macOS through the port forwards; on a Linux server (4
cores) it ran in a Python container on Renode's Docker network. Ranges cover at least 3
runs; the load average is given where it differed.

| | Mac | Linux |
|---|---|---|
| default suite (`pytest -q`, Python simulator) | 163–175 s (load 2–3) | 143–146 s (load 1) |
| the same after the simulator stops at once (`2ab5283`; a Mac run at load 55 left out) | 109–117 s | 105–129 s |
| Renode up: start to monitor prompt (not counting 28–59 s of apt-get for iproute2 and socat, which a derived image saves) | 3.3–4.5 s | 3.0–4.6 s |
| first flash on a fresh Renode, until the banner | 4.8–6.9 s | 4.4–6.9 s |
| flash again / reset / power cycle, until the banner | 0.8–0.9 / 0.5–1.0 / 0.6–0.7 s | 0.5 / 0.4 / 0.4–0.9 s |
| REST call / test API call (Python simulator: 1–6 ms) | 15–20 / 3–4 ms | 10–34 / 2–7 ms |
| update, all phases (120 KB; Python simulator: 0.5 s) | 6.7–15.5 s | 7.4–15.2 s |
| `test_dummy_firmware.py` and `test_renode.py` (7 tests) | 60–77 s (load 2–7) | 89–101 s (load 1–2) |
| the two A/B scenarios in one pytest run, 10 runs | 19–27 s; 25–30 s with 3 busy cores | 21–56 s (load 3–7) |

Boots cost little: Renode skips the time the CPU sleeps. Updates are what cost. The upload is
bound by the flash model and by frames the Ethernet model drops while its receive ring is full,
and the reconnect comes in steps of the REST timeout (3 s). A scenario without an update takes
4–7 s on both hosts, one with an update 10–32 s. Today's suite runs about 10 updates and 9
uploads that fail verify. On Linux, connects to the monitor in quick succession took 1 s at
times (up to 6 of 20: a retransmitted SYN while Renode still frees the last client's slot), and
the backend opens one per operation and per availability check (one connection since
`a6d49d3`, below). Docker Desktop's port forward
hides that on the Mac. An idle Renode kept one core 70–85 % busy (Mac).

Run unchanged, with `dummy-device` swapped for the firmware and a fresh flash before each test,
9 of the 64 integration tests that use the Python simulator pass (3 of them with fake tools),
and 11 with the version strings swapped. Six test the simulator itself. Eleven check backends
against fake tools (probe-rs, OpenOCD, uhubctl, the Saleae server's simulated analyzer) and need
no device. The rest need test changes (versions, the default interface, the dummy bench's
resource names, pokes into the simulator), a second firmware version for A/B (the `build`
variants), or what is missing: PWM and an analyzer that sees a Renode pin (signals, analyzers),
`erase` and `matches` in the `renode` backend (safety, `ensure_state`), a GDB server in the
firmware's machine, and a pty for the scenarios that remove or bridge one. The two A/B scenarios
passed in all 36 runs (23 on the Mac, 13 on Linux). Seen on the way:

- The lease test fails on Linux (8 of 12 runs, none of 12 on the Mac). `describe_target` reads
  the lease after checking the backends, which takes about 1 s there because of the monitor
  connects: longer than the test's 0.3 s idle release.
- A flipped last byte of the signed image passes the firmware's verify: it is in the signature,
  which only MCUboot checks. MCUboot rejects the image and boots the old one faster than the
  reconnect polls, so `down_first` never sees the device go down and the update fails after
  120 s. The example bench suite and `test_update.py` flip that byte. It fails fast since
  `e630a83` (below).
- The first REST request on a newly created machine timed out once (3 s, no retries).
- On the firmware a serial reply can arrive in pieces; a test that reads it with one
  `iface_receive` gets the first bytes only.

**Stage 3 gaps closed (2026-12-25).** On the Linux bench as above, Renode in the bench's image.

- **One monitor connection** (`a6d49d3`). Renode's monitor serves one client at a time: a second
  one connects but gets its prompt only once the first has gone. The backend keeps one
  connection per Renode for all sessions of its process, the availability checks included, and
  closes it after 2 s without an operation, so other clients get their turn, or when the last
  backend on it closes. `target_describe` took 1.02 s in each of 20 runs, now 2 ms; a describe
  and a reset 1.28 s, now 0.14 s; a power cycle 0.30 s, now 0.13–0.20 s. The two Renode test
  files took 89 s before and after: their time goes into updates and boots.
- **`matches` and `erase`** (`cfd6058`). Reading flash back through the monitor is slow (64 KB
  in 15 s), so `matches` hashes the image's segments in Renode's own Python (192 KB in 0.02 s):
  `ensure_image` skips a flash the machine holds and redoes one whose flash changed. `erase`
  writes 0xFF over the board's flash and leaves the CPUs halted.
- **A restart quicker than the poll** (`e630a83`, `41adc0f`). The reconnect reads the device's
  uptime (`get_status`, `$.uptime_s`) before `activate` and counts a lower one afterwards as the
  restart. Right after a boot the uptime read 0 at `activate`, as Renode's clock runs slow while
  it takes the upload, so the updater first waits until it reads 2. The flipped last byte now
  ends the update in 9–18 s (3 of 3), not after 120 s. The pinned release updates to its own
  version, so its check passes all the same; the update says so in a warning.
- **One machine's power** (`ec16c45`). In Renode 1.16.1 `machine Pause` on one machine holds
  the others' virtual time as well; halting its CPUs (`IsHalted`) doesn't. So power off halts
  the machine's CPUs, and flash, erase and reset pause and restart only their own machine.
  Renode's reset keeps the CPUs halted, and `machine Start` runs nothing in an emulation that was
  never started, so the backend starts the emulation as well. With every CPU halted, virtual
  time raced ahead (11 s in 3 s) and a machine powered on afterwards took 5.5–7.9 s to boot
  instead of 0.2–0.4 s; the emulation is now paused while no CPU in it runs (boots 0.3–1.5 s).
  `test_firmware_and_shell_module_share_one_renode` cuts the shell's power while the firmware
  answers REST and resets. The Renode tests (now 9) took 126–128 s, 115–129 s on the commit
  before, the power cuts during the update included.
- **Paused before halted** (2026-12-26). The first run on GitHub showed what the pause above left
  open: it came a few commands after the CPUs were halted, and `machine Pause` doesn't hold the
  virtual time. Measured with 1 s between the two, the time ran 57 s ahead and the next boot took
  56 s. Now `pause` stops the whole emulation before CPUs are halted, for every flash, erase, reset
  and power switch: with the same 1 s nothing is gained.
- **The first REST request** (`3d3859b`, `8c04165`). On about 1 of 12 fresh machines the
  update's first request timed out (reported as `prepare`). The firmware prints its banner when
  it tells Zephyr's HTTP server to start, not once the server listens, and the REST interface
  has no retries on purpose, as one after the 3 s timeout could miss a restart. `device_wait`
  repeats a call until the device answers; the target's `app` state and the tests' fixture
  wait for `get_status` over REST after the banner. On the Mac it answered at the first try,
  0.03–0.08 s after the banner (3 of 3), and the firmware's tests passed (7 of 7). Better still
  in the firmware: the banner once the server listens.
- **Still open.** A B release of the firmware: A to B in Renode runs on a local build only
  (`DUMMY_FIRMWARE_UPDATE`). A serial reply in pieces: `iface_receive` returns with what has
  arrived, and reading up to a pattern would change every front end. On a Renode that had run
  `test_renode.py` before, its GDB check read bytes left from the last GDB connection; on a fresh
  Renode it passes.

## Next step

Two spikes, then decide: accepted or not.

- The sniffer, outside both repos: boot its bootloader and app in Renode on Linux until the
  REST API answers `get_version` through the TAP. That settles the gaps above.
- EmbeddedRig: stage 1 above (done, see the spike results, except the boot on the Mac), then
  stage 2, the dummy firmware with REST and the update.
