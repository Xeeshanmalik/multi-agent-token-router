# M4 implementation and acceptance record

Status: **implementation integrated; offline verification and independent review cleared;
live acceptance pending**. Final evidence: [m4-integration.md](m4-integration.md).
Base is merged M3 `8bcbc27`, frozen seed `680d1ed`.
Work is isolated on `integration/m4` in `/private/tmp/agentstack-m4-integration`.
The source checkout and prior worktrees are preserved. The user authorized implementation
with "go" after the three assignments. Frozen interfaces and tasks remain in
`m4-interfaces.md` and `tasks/M4-B1.md`, `M4-B2.md`, `M4-B3.md`.

## Scope decision approved

On 2026-12-11 the user approved the minimal token-comparison view in M4's existing `stats`
command. No new flags/experiment execution. `--web` and full dashboards remain M5. The
coordinator owns this CLI and metadata-only telemetry implementation after go; preparation
freezes the models/ports and persistence design without wiring runtime commands or services.

## Work split and exclusive ownership

| Owner | Exclusive production scope | Test scope |
|---|---|---|
| B1 | `context/repomap.py`, `context/map_*.py`, `context/symbols.py`, `context/symbols_*.py`, `context/cache.py`, `context/cache_*.py` | Unit `test_m4_map_*.py`; integration `test_m4_map_*.py` |
| B2 | `context/briefs.py`, `context/brief_*.py`, `context/state.py`, `context/state_*.py` | Unit `test_m4_brief_*.py`, `test_m4_context_state_*.py`; integration `test_m4_brief_*.py` |
| B3 | `context/select.py`, `context/select_*.py`, `context/measurement.py`, `context/measure_*.py` | Unit `test_m4_select_*.py`, `test_m4_measure_*.py`; integration `test_m4_measure_*.py` |
| Coordinator | All contracts/private declarations; state/telemetry migrations; configuration; CLI/stats/runtime; Director/adapters/preamble/session wiring; context package initialization; dependencies/CI; shared fixtures/docs/tasks; integration/review | Contract/migration/ownership, CLI, privacy and combined end-to-end checks |

New M4 worktrees started from one verified seed. Old M3 branches were not reset/reused.
B1/B2/B3 may only add helpers under their listed prefixes. Existing M3 modules and all
shared changes remain coordinator-owned. Requests for shared changes precede implementation.

## Frozen interfaces

Shared records/protocols stay behind `agentstack.contracts`; declarations may be split into
small acyclic private modules. No agent redefines shared types.

- Repository map: immutable repository/snapshot identity, file paths and content digests,
  language, symbols with line ranges, bounded purpose and summary-usage metadata. Mapping
  receives the coordinator's local summarizer, token accounting and absolute deadline.
- Selector: task/classifier hints plus a map snapshot become ranked path/line-range
  references with reasons. It returns references, not copied file bodies or transcripts.
- Brief: Goal, Acceptance criteria, Relevant files, Constraints, Findings, Decisions,
  Last failure and Open questions. Creation/update/rendering are bounded and atomic;
  compression uses only the supplied local service and returns truthful token usage.
- Context state: task/brief references, selected snapshot/digests, deduplicated findings and
  session bindings. A session is bound to task/provider/role/workspace/model/CLI identity;
  incompatible or unavailable identity cannot silently reuse a provider conversation.
- Measurement: paired baseline/brief runs carry task/base/config/model/CLI provenance,
  evidence kind, success state, provider-reported usage and local packing overhead.
  Missing usage stays unknown. Estimates remain labeled estimates; fake evidence never
  satisfies live acceptance. Records contain hashes/IDs/counts, not prompts or transcripts.

Constructors and exact method signatures are frozen in docs/m4-interfaces.md and contracts.py.
B1 and B2 can build against injected services independently. B3 starts against typed map
records; real-component tests follow B1 integration. The coordinator combines all three.

## Required behavior and acceptance tests

1. Map/cache: Python AST plus verified Tree-sitter JS/JSX/TS/TSX parsing, correct symbol line
   ranges, bounded local purpose generation, explicit unsupported-language fallback, and
   deterministic output. No runtime grammar downloads. Cache identity includes content,
   parser/model identity and working-tree changes; same-HEAD edits, untracked files,
   deletions, renames and corrupt/stale caches cannot reuse obsolete context.
2. Selection: lexical/symbol/classifier matching plus bounded ripgrep, stable ranking,
   merged line ranges and token budgets. Use argument lists, no shell/preprocessor/config
   execution. Bound stdout, runtime and process-group cleanup. Respect ignore/exclusion
   rules; reject path/symlink escapes and stale snapshots.
3. Brief/state: all eight sections, approximately 1,500-token cap with an explicit counting
   method, deterministic fallback on local-model failure, deduplicated findings, atomic
   locked persistence and safe restart. Invalid IDs, symlinks, stale revisions and concurrent
   updates cannot overwrite unrelated tasks or escape the managed project directory.
4. Handoff/resume: every worker gets the shared <=150-token preamble and a brief reference;
   conventions already read natively from AGENTS.md are not copied into prompts. First
   attempts, lateral fallback, escalation and independent review get the correct updated
   brief. No prior transcript is handed to another provider. Persisted resume bindings
   remain separate by provider/role/workspace/model identity and pass privacy again.
5. Privacy: selected paths, map purposes, brief contents and task-local history all remain
   subject to the M3 guard. Summarization cannot unlock a prior privacy exclusion. Private
   cache/brief content, filenames, obsolete ranges or provider session history cannot leak
   into an otherwise permitted cloud call. Preserve M3 dry-run and deadline behavior.
6. Measurements: five same-task pairs in clean independent worktrees, with/without briefs,
   matched base/config/model/CLI provenance and independent sessions. Include all attempts,
   reviews and local packing overhead; report unknowns, failures and incomparable pairs.
   Tests use fake evidence. Actual token savings and live acceptance require an explicitly
   authorized live batch with real usage, not character estimates or canned fake totals.

## Coordinator sequence

1. Publish the verified typed records/service signatures, ownership and agent assignments,
   then wait for go. Persistence adapters/migrations and CLI wiring are implemented only
   after go, under the frozen interfaces.
2. Prepare separate B1/B2/B3 branches/worktrees and complete paste-ready prompts with exact
   interfaces, dependencies and tests. Do not automatically launch new agent sessions.
3. Integrate returned component work; own Director/runtime/CLI/preamble/privacy/session
   wiring and combined tests. Keep later M5/M6/M7 features outside this work.
4. Run full AGENTS.md checks and installed-wheel checks; commit and request independent
   exact-source review. Fix findings and record verification separately from live acceptance.

## Dependency/API evidence

In the isolated project environment, installed and empirically checked:
`tree-sitter 0.27.0`, `tree-sitter-javascript 0.25.0`, `tree-sitter-typescript 0.23.2`.
Python stays on the standard-library AST; JS/JSX, TypeScript and TSX have explicit grammars.
Parser construction and valid sample trees were checked against the installed packages.
The API reference is the [upstream Python binding documentation](https://github.com/tree-sitter/py-tree-sitter).
`rg 16.0.0` help/version were checked, including fixed patterns, JSON, line numbers,
glob/exclusion controls and `--no-config`. Dependencies are project-local and locked;
no global tools, models or server activation were installed/performed.

Preparation verification: **915 offline tests passed in 66.83 seconds**, including the three
new installed-grammar compatibility cases and all 912 merged M3 tests. Ruff formatting/lint
passed (148 files); strict mypy passed (79 source files); `git diff --check` passed.
This verifies the parser dependency baseline and existing system, not M4 map/brief/selection
implementations, token savings, or live acceptance.

The M4 five-task live comparison, M3 live demo and Phase B live checks all remain pending.
Paid calls, model downloads, image pulls, global installs and persistent service changes
still require their specific consent. This preparation does not mark any of them passed.

## Frozen-interface handoff verification (2026-12-11)

- Full offline suite: **961 passed in 64.29 seconds**; Ruff format/check passed (158 files)
  and strict mypy passed (84 source files). `git diff --check` passed.
- The offline built/isolated installed wheel resolved all public context protocols, retained
  the four-field worker schema, read legacy task records without context, round-tripped new
  context references and validated exact brief hashes. Telemetry still reports schema v2.
- The seed contains shared declarations/invariants, compatibility tests, ownership and gated
  assignments only. No mapper/selector/brief/comparison service, persistence migration,
  runtime/stats wiring, agent execution or live acceptance has been implemented/run here.
- Shared declaration modules remain under 400 lines. Existing M3 signatures remain intact;
  TaskRecord gains an optional same-task context reference with legacy default None.
- The final seed commit and clean branch/worktree heads are reported in the handoff. Agent
  prompts initially permit read-only planning and explicitly wait for GO M4 implementation.
