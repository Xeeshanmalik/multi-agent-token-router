# M4 shared interface and ownership freeze

Status: **implementation authorized by the user's subsequent go; live acceptance pending**.
This document records the shared seed's frozen interfaces. Base is merged M3
`8bcbc27` and parser preparation `b40f6b6`. All agent worktrees started at seed `680d1ed`.
Integration and verification results are recorded separately in docs/m4-plan.md.

## Approved scope and ownership

On 2026-12-11 the user approved the minimal token-comparison stats view in M4. Keep existing
`stats --since 7d|24h` flags. It will only read/compare recorded observations: no calls,
prompts, agent probes, DB creation/migration or experiments. No new flags. `--web` and full
spend/routing dashboards remain M5 (exit 3 naming M5). CLI behavior is unchanged in this
preparation seed; coordinator implements it after go.

| Owner | Production files under src/agentstack | Tests |
|---|---|---|
| B1 | context/repomap.py, map_*.py, symbols.py, symbols_*.py, cache.py, cache_*.py | unit/integration test_m4_map_*.py |
| B2 | context/briefs.py, brief_*.py, state.py, state_*.py | unit test_m4_brief_*.py, test_m4_context_state_*.py; integration test_m4_brief_*.py |
| B3 | context/select.py, select_*.py, measurement.py, measure_*.py | unit/integration test_m4_select_*.py, test_m4_measure_*.py |
| Coordinator | All other paths: contracts/private declarations, DDL/migrations, workspace/state.py, telemetry stores, config, CLI/stats/runtime, Director/adapters/preamble/session wiring, context/__init__.py, dependencies/CI, shared fixtures/docs/tasks and integration/review | contract/migration/ownership, CLI, privacy and combined end-to-end checks |

Exact patterns: tasks/m4-ownership.json. Shared changes are requested before coding against
them. No agent edits another owner's files or redefines shared types.

| Agent | Branch | Worktree |
|---|---|---|
| B1 | m4/b1-maps | /private/tmp/agentstack-m4-b1 |
| B2 | m4/b2-briefs | /private/tmp/agentstack-m4-b2 |
| B3 | m4/b3-selection | /private/tmp/agentstack-m4-b3 |

B1/B2 work independently against injected ports. B3 starts with typed fake maps, then tests
the real B1 service after coordinator integration. Coordinator supplies local text/counting
and atomic state/measurement stores after go. B2 persistence integration follows that store
dependency. Missing dependencies are reported, never replaced with production stubs/skips.

## Shared records and ports

All consumers import from agentstack.contracts. The private _contract_base/_contract_models/
_contract_ports/_context_models/_context_ports/_measurement_models modules are coordinator
declarations, not extension points. Existing public names and strict four-key WorkerResult
schema are preserved. New records are frozen/extra-forbid; data is not mutation authority.

- TokenUsage preserves nullable counts. unknown requires NULL counts; no_calls explicitly
  means 0/0. Reported/tokenizer/estimate provenance is retained; missing is never zero.
- TokenEstimate is a budget counter with method/identity, not provider usage. No heuristic
  count is represented as measured savings. LocalTextResult includes observed/unknown usage.
- LocalTextService is coordinator-supplied, local-only, through the existing shared client/
  FIFO gate and absolute deadline. No server/model switches, starts or downloads.
- ContextLimits defaults: 2000 files, 1 MiB/file, 16 MiB total, purpose 40 tokens; brief
  <=1500 counted tokens and <=6000 UTF-8 bytes. Agents introduce no config keys.
- MapFile holds relative canonical path, language, content digest/line count, parser label,
  structural symbols, one-line purpose and an explicit skipped reason when uninspected.
  Never invent opaque-file hashes/symbols. LineRange is inclusive and one-based.
- RepositoryMap binds actual repository/content inventory, parser and summarizer identities
  into snapshot_id, with completeness/warnings/local usage. ContextPack contains only
  digest-bound ContextReferences (path/range/reason), never copied bodies/transcripts.
- BriefDocument has all eight sections: Goal, Acceptance criteria, Relevant files,
  Constraints, Findings, Decisions, Last failure, Open questions. BriefUpdate cannot replace
  authoritative goal/criteria/constraints. Updates increment revision once, deduplicate and
  preserve privacy_locked. Shortening content never unlocks a prior exclusion.
- RenderedBrief validates the exact UTF-8 digest and budgets. Raise ContextBudgetError
  rather than silently changing/dropping authoritative requirements that alone cannot fit.
- BriefReference is an immutable local stored revision. TaskContextState stores references/
  digests/scoped sessions/privacy flag, not brief/task text or transcripts. All child task
  IDs must match. TaskRecord.context defaults to None; old state remains readable.
- SessionIdentity binds task/provider/role/canonical workspace/resolved model/CLI version/
  privacy digest. Unknown/default/same identities are not resolved. SessionBinding adds
  opaque session ID, context digest, brief revision and aware time. IDs stay local only.
- ContextRunOptions has internal baseline/brief mode, paired experiment/sample IDs and
  fake/live/unverified evidence. Coordinator sets provenance; this grants no paid consent.
- ContextMeasurement/ExecutionIdentity/comparison records accept only hashes, identities,
  counts, outcomes and bounded labels. Global telemetry accepts no prompt/brief/transcript/
  path/session-ID fields. Missing model/version identities remain unknown.

Protocols in contracts.py are executable and authoritative, including keyword names/defaults.
The concrete entry points are frozen as follows:

```python
# B1, context.repomap
RepositoryMapBuilder(local: LocalTextService | None, counter: TokenCounter,
                     *, limits: ContextLimits = ContextLimits())
# implements RepositoryMapService.build / validate
build(repo: Path, *, deadline: float | None, persist: bool) -> RepositoryMap
validate(snapshot: RepositoryMap, *, deadline: float | None) -> bool

# B3, context.select
ContextSelector(mapper: RepositoryMapService, counter: TokenCounter, *, rg_binary: str = 'rg')
select(task: TaskSpec, snapshot: RepositoryMap, *, hints: Sequence[str] = (),
       max_tokens: int = 1200, deadline: float | None) -> ContextPack

# B2, context.briefs
BriefBuilder(local: LocalTextService | None, counter: TokenCounter,
             *, limits: ContextLimits = ContextLimits())
# implements BriefService.create / update / render / persist, exact signatures in contracts

# B2, context.state
ContextSessions(store: ContextStateStore)
# implements ContextSessionService.load / save / resume / remember

# B3, context.measurement
TokenComparator()
compare(records: Sequence[ContextMeasurement]) -> Sequence[TokenComparisonReport]
```

## Cache and persistence

Map/cache identity must include actual content/inventory, parser/summarizer versions,
counter identity and all effective limits that affect the result.
HEAD/mtime/size alone are insufficient. Recheck same-HEAD dirty, untracked, renamed/deleted
and same-size/restored-mtime edits; reject corrupt/stale roots/paths/symlinks. Project-local
`.agentstack/cache/repomap-<head>.json` is versioned/checksummed; dirty overlays are content
snapshots, never a HEAD-only hit. Update only unchanged digest/identity-matching file records.
Cache contains no raw source bodies. persist=False creates no cache/lock/state files.

B2 persists immutable `.agentstack/briefs/<id>/r<revision>-<digest>.md` revisions. Identical
repeats are idempotent; corruption at an existing digest path is refused. Concurrent
same-revision candidates with different digests may exist; atomic state CAS adopts only
one. Replacing the active revision with different contents is refused. An unadopted candidate
after failed CAS is harmless, not the active brief or an obstacle to a later valid candidate.
B2 never delivers into worktrees. Coordinator delivers the approved rendition as
`.agentstack/briefs/<id>.md` inside the owned workspace, avoiding source-path escapes or
sandbox weakening. Coordinator owns delivery manifests, code-fingerprint/staging exclusions
for owned artifacts, prevention of artifact commits, and reviewer-brief mutation checks.

Coordinator extends workspace.state.JsonTaskStore to implement ContextStateStore after go.
get_context returns None for an existing task without context, KeyError for missing task.
save_context uses the existing interprocess lock and atomic temp/fsync/rename. expected_revision
None creates revision 1 only when absent; incoming revision must be 0. For an existing
context, incoming/expected revisions must match; save increments once. Conflict raises
ContextConflictError, never silently retries a stale overwrite. Preserve every other task
field, attempts/cost/fingerprint and other tasks; a prior privacy lock cannot be cleared.
Ordinary TaskStore.put cannot erase a concurrently saved context. Existing optional-field
state needs no layout-version bump; coordinator owns compatibility/concurrency checks.
An existing active brief cannot be cleared, moved backward, replaced at the same revision
with a different digest, or advanced by more than one revision. First adoption is revision 1.

Resume requires exact identity and an adopted brief. A binding from a future brief revision
is invalid; at the current revision its digest must match. An older binding may resume on a
newer brief only with the same exact identity/privacy scope; coordinator rechecks raw context
and supplies the new brief as a fresh message. This permits useful follow-up cache reuse
without reusing a conversation across roles/scopes. A sticky privacy lock prohibits cloud
resume. Unknown identities, corrupt/future state and duplicate bindings fail closed. A
comparison pair starts with independent sessions/caches. Reads/constructors create nothing.

## Measurement and minimal stats

Coordinator implements SQLite v3 after go; the preparation seed keeps schema v2. Add only
context_measurements: task_id PK/FK, experiment_id, sample_id, mode, evidence, created_at and
validated ContextMeasurement JSON. Index experiment/evidence/sample/mode and created_at.
Do not constrain unique pair/mode: distinct task IDs for that pair are duplicate evidence
to report. put is idempotent for identical task payloads and rejects conflicting replacement.
list(since=aware_datetime) reads without creation/migration; missing/v2 stores have no rows.
Reads create no durable project/global DBs or sidecars: a private transient, bounded DB/WAL
copy preserves committed WAL observations and is removed on exit. Unstable concurrent copies
fail closed; immutable SQLite reads are not used to silently ignore WAL data.
Corrupt records are bounded safe errors, never displayed as raw validation input or silently
dropped to manufacture completeness. Task-text
opt-in does not permit text or session IDs in the measurement table.

B3 groups by (experiment_id,evidence), then sample_id. Status precedence: duplicate mode,
missing mode, failed/incomplete outcome, provenance mismatch, unknown usage, comparable.
Provenance matches repo/base/task/config hashes and the actual execution identity sequence;
each model/CLI version must be resolved, not default/unknown aliases. Changed executions are
incomparable, not savings attributed to briefs. Never mix fake/live/unverified groups.

Comparable total = reported provider input+output across ALL attempts/reviews/local workers
plus local map/brief compression input+output. Packing no_calls=0 is allowed. Estimates,
tokenizer counts, partial/missing counts and unknown overhead yield unknown_usage. Signed
savings = baseline - brief; negative means increased usage. No clamping, dropping failures,
best-of duplicate selection or missing-as-zero. Aggregate totals/savings are NULL unless
every pair is comparable. complete means complete data, never milestone acceptance.
Stats labels evidence/methods; fake-only stores say no live comparison is recorded.

Live M4 acceptance needs the SAME five distinct sample tasks in fresh independent baseline/
brief worktrees/sessions, matching provenance, successful verified/reviewed outcomes and
actual reported counts including overhead. It needs an explicitly approved live batch.
Fake fixtures, estimates and passing tests do not satisfy it. M3/Phase B live checks remain
pending too; preparation authorizes no live/paid/model/service actions.

## Implementation gate

Tasks initially permit read-only planning only. Wait for explicit GO M4 implementation.
After go, implement only assigned paths, use fakes/local fake HTTP/isolated repositories,
verify help/version, retain full typing/docstrings/small modules, and run the full AGENTS.md
checks. Commit feat(m4), report SHA/results/dependencies and stop. No new installs, pushes,
paid/live calls, downloads, source-destructive operations or sandbox weakening by agents.
Coordinator retains shared changes, combined tests, wheel verification and final review.
Preserve all M3 deadline/FIFO, privacy/history, consent/budget, unknown-cost, read-only,
independent-review, merge-seal, artifact and dry-run guarantees throughout integration.
