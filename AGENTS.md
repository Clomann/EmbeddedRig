# AGENTS.md

Guidance for coding agents (and humans) working in this repository.

## What this is

EmbeddedRig is a generic automation layer for embedded integration tests: build, flash, console,
device APIs (REST, text commands), software update and bench instruments. A core library is
driven by three thin front ends: an MCP server, a pytest plugin and a CLI.

- Plan and milestones: [PLAN.md](PLAN.md)
- Architecture: [doc/arch.md](doc/arch.md) (diagram source: `doc/images/architecture.drawio`)
- Design decisions: [doc/design_decisions/](doc/design_decisions/), one numbered file each;
  follow them, and add a new one rather than silently departing from one

## Commands

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'   # setup
git submodule update --init        # third_party/: external projects (decision 0003)
.venv/bin/pip install -e .          # re-run after changing entry points in pyproject.toml
.venv/bin/pytest -q -n 4 --dist loadfile   # tests (hardware and Renode tests skipped; --run-hardware, --run-renode)
.venv/bin/pytest -q -n 4 --dist loadfile --gate   # fast gate while working on the bench layer (decision 0008)
.venv/bin/lint-imports              # layering rules
.venv/bin/ruff check src tests      # lint
```

All three checks must pass before every commit.

## Layout and layering

Folders mirror the architecture: `frontends/`, `core/`, `bench/`, `device/`, `simulators/`,
`testing/`; YAML profiles live in `profiles/`. `third_party/` holds external projects as git
submodules (embedded-debugger-mcp, a fork); nothing here imports them. `deploy/` runs a bench in
containers (decision 0012), with containers for a board's tools in `deploy/tools` (decision 0013);
nothing of a particular bench goes into it. Rules (enforced by
`lint-imports`):

- Imports point downward only: `frontends → core → bench | device`.
- Implementations (`bench/`, `device/`) may import only `core.results`, `core.errors` and
  `core.host` from the core.
- `simulators/` never imports other embeddedrig packages; simulators speak wire protocols only.
- `src/embeddedrig_panel/` (the control panel) is an MCP client: it and `embeddedrig` never import
  each other. What it needs from the bench comes from tools and resources of the server; add
  it there (core first) rather than reaching into the library.

## Conventions

- Python ≥ 3.11, `from __future__ import annotations`, type hints everywhere.
- Interfaces are ABCs at the top of each layer (`bench/capabilities/`, `device/*/base.py`).
- Implementations are registered through entry points in `pyproject.toml`
  (`embeddedrig.backends`, `.transports`, `.protocols`, `.api_providers`, `.updaters`) and declare
  their metadata as class attributes (`PROVIDES`, `HOSTS`, `REQUIRES_EXE`, `SETTINGS`, ...), not via core
  imports. Optional `check_available(ctx, config) -> str | None` returns a reason when unusable;
  optional `check_present` the same for the instrument itself (bench status, decision 0007).
- Front-end-facing operations return `core.results.Result`; failures raise subclasses of
  `core.errors.EmbeddedRigError` with a stable `code`.
- Front ends contain no logic; add behaviour to the core (`core/lab.py`) and expose it.
- Config models are pydantic; profiles are YAML in `profiles/{benches,boards,targets,apis}`.
- Everything target-specific is a **dummy** for now (`dummy-*` profiles, `dummy` backend,
  dummy device simulator). Don't invent real board details.
- MCP SDK is v2: `from mcp.server.mcpserver import MCPServer` (not `FastMCP`).

## Tests

Prefer few end-to-end and A/B tests over many unit tests; the maintainer has to keep track of
them all.

- `tests/integration/` is the main suite: scenarios through the MCP tools (or `Lab`) against the
  dummy device simulator, which doubles as the regression bench. Every feature gets a scenario.
- A/B tests run one scenario on two variants and compare (two firmware builds, two interfaces,
  before/after an update).
- `tests/unit/` only for logic that is hard to reach end to end (factory selection, config
  validation, parsers); use the mocks in `embeddedrig.testing`. Don't mirror every module.
- `tests/hardware/` is marked `hardware` and skipped by default: a smoke test for a real board, any
  target profile, and power cuts during an update (with `--run-power-cuts` as well). They flash and
  cut the power, so ask before running them on a board. Tests that need a running Renode are marked `renode` (`RENODE_HOST`, `RENODE_SHARED_DIR`) and skipped by default too;
  CI runs them against a Renode of its own (`tests/renode-up.sh`, Linux);
  `test_dummy_firmware.py` downloads the dummy firmware's pinned release, or takes a local
  build (`DUMMY_FIRMWARE_HEX` with `DUMMY_FIRMWARE_RESC`; `DUMMY_FIRMWARE_UPDATE` for an update
  to another version).
- `test_elf_tools.py` runs by default on the same release's ELF, downloaded once into pytest's
  cache (SHA-256 checked); without a network and no cached copy it skips.

## Releases

Set the version in `pyproject.toml`, the README's quick start and `deploy/README.md`, and describe it in
`CHANGELOG.md`. The maintainer pushes the tag `vX.Y.Z`; `.github/workflows/release.yml` runs CI again and
then publishes the package and the images on GitHub. Nothing with Saleae's software may be published
(decision 0012).

## Commits

Follow the commit skill in [.agents/skills/commit-notes/SKILL.md](.agents/skills/commit-notes/SKILL.md):
Conventional Commits, smallest semantically coherent change per commit, every commit passes the
checks above. `.claude/skills` is a symlink to `.agents/skills` for harnesses that look there.
