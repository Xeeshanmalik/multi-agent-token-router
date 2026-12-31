# AGENTS.md — agentstack

Spec: `docs/BUILD_PROMPT.md`. Verified CLI flags: `docs/cli-contracts.md`.

## Project

- Python 3.12, `uv`, src layout: `src/agentstack/`, tests in `tests/unit/` and `tests/integration/`.
- **Verify command:** `uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run pytest -q`
- **Shared interfaces live in `src/agentstack/contracts.py`** (and the telemetry DDL in
  `src/agentstack/telemetry/schema.sql`). Import from there; never redefine these types.
  **Changing either file needs integrator approval.**
  The integrator also owns `_contract_models.py`, `_contract_ports.py` and telemetry migration
  files. These are internal declarations behind the same public import surface, not agent
  extension points. M3 agents must follow `docs/m3-interfaces.md` and their exclusive task files.
  M4 agents must follow `docs/m4-interfaces.md` and their exclusive task file under `tasks/`.
  All `_contract*`, `_context*` and `_measurement*` declarations remain integrator-owned.
  M4 preparation does not authorize component implementation; wait for the user's go.
  M5 agents follow `docs/m5-interfaces.md` and `tasks/M5-B*.md`. The next-stage go authorizes
  M5 implementation; all surface/stats declaration modules and shared wiring stay integrator-owned.
  M6 interfaces are in `docs/m6-interfaces.md` and `tasks/M6-B*.md`. The user approved schema
  v4/golden v1 and implementation on 2026-12-28; agents start from the coordinator seed SHA.
  All `_adaptive*` / `_eval*` declarations, telemetry migrations, CLI/runtime and shared
  reporting integration remain coordinator-owned; agents follow their exclusive allowlists.
- Commands not built yet exit with code 3 and name the milestone that delivers them.
- Milestones: `feat(mN): …` commits; stop after each, report and wait for "go".

## Working rules for the coding agent (from BUILD_PROMPT §8)

- **Verify, don't guess.** Run each tool's `--help`/`--version` before coding against it; adapt to what it prints and record it in `docs/cli-contracts.md`.
- **Consent before cost.** No paid agent calls, model downloads, image pulls or global installs without my explicit go-ahead in this session. Unit tests and CI use `fake.py` and the fake OpenAI server only.
- **Ask only when it matters.** For a costly-to-reverse choice (data model, config schema, CLI surface), ask one concise question. Otherwise choose the simplest option, note it in the report, and continue.
- **Complete, small, typed.** No placeholder TODOs, no dead code; full type hints; modules under ~400 lines; docstrings on public functions; one behavior per test.
- **Safety.** No destructive git commands on my working tree, no secrets in output or commits, never weaken a sandbox to make a test pass.
- **Be economical.** Read files selectively, don't echo large files, keep reports short.
