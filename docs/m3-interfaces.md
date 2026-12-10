# M3 interface and ownership freeze

Original seed status: **preparation only**; publishing it did not start agent execution.
M3 components have since merged; see `m3-integration.md` for runtime integration status.
Phase B merged in PR #13 as `ee60146`; reviewed source
was `d6d0043`. See `phase-b-acceptance.md` for live checks that remain pending.

All consumers import shared records/protocols from `agentstack.contracts`. Its coordinator-owned
internal `_contract_models.py` and `_contract_ports.py` keep declaration modules small and
acyclic. They are not alternative import surfaces or agent-owned extension points. Do not
redeclare shared types in agent modules. Existing `Adapter`, `Backend`, `TaskSpec`, routing
records, enum values and worker-result JSON schema retain their public names.

## Baseline, branches and dependency order

The coordinator publishes `integration/m3-contracts` and creates three clean worktrees:

| Agent | Branch | Worktree |
|---|---|---|
| B1 | `m3/b1-routing` | `/private/tmp/agentstack-m3-b1` |
| B2 | `m3/b2-runtime` | `/private/tmp/agentstack-m3-b2` |
| B3 | `m3/b3-orchestration` | `/private/tmp/agentstack-m3-b3` |

All start from the exact seed commit reported by the coordinator. Do not reset/reuse the old
Phase B worktrees, cherry-pick old implementations, or move the shared seed branch.
B1 and B2 can implement independently against these contracts. B3 can develop unit tests
using typed fake services. Once the coordinator combines B1/B2 on `integration/m3`, B3
updates from that combined base and adds real-component integration tests using FakeAdapter.
Missing dependencies must be reported, not replaced with placeholder production modules or
skipped acceptance tests. The coordinator alone merges component work and requests review.

## Exclusive ownership

| Owner | Production files under `src/agentstack/` | Tests |
|---|---|---|
| B1 | `director/rules.py`, `policy.py`, `privacy.py`, `classifier.py`, `routing_*.py` | `tests/unit/test_m3_routing_*.py` |
| B2 | `workspace/**`; `director/budget.py`, `budget_*.py`, `verify.py`, `verify_*.py`; `telemetry/db.py`, `db_*.py` | Unit prefixes `test_m3_storage_`, `test_m3_workspace_`, `test_m3_budget_`, `test_m3_verify_`; integration `test_m3_workspace_*.py` |
| B3 | `director/dispatcher.py`, `review.py`, `orchestrator.py`, `task_notes.py`, `orchestration_*.py` | `tests/unit/test_m3_orchestration_*.py`; `tests/integration/test_m3_director_*.py` |
| Coordinator | Public/private contracts; telemetry DDL/migrations; config; `cli.py`, `commands/**`, `director/runtime.py`, `director/__init__.py`; all existing adapter/client/backend changes; shared fixtures/conftest; docs/tasks; dependencies, packaging and CI | Contract/migration/ownership, CLI and cross-component integration checks |

Agents may add helpers only within their listed prefix/directory. No agent edits another
owner's paths, shared fixture files, contract declarations, schema, configuration or CLI.
Shared-change requests go to the coordinator before coding against a proposed change.

## Shared records

The executable definitions in `contracts.py` are authoritative; these notes define semantics.
New records are frozen Pydantic records with extra fields forbidden. USD amounts must be
finite and non-negative; timestamps are timezone aware.

- `RoutingContext`: `repo_root`, referenced/planned `paths`, `status_summary`,
  `repo_map_excerpt`, `context_tokens`, `multimodal`, absolute monotonic `deadline`.
  Privacy examines full supplied text/references before classifier input is clipped.
- `RunOptions`: `forced_agent`, `readonly`, `dry_run`, optional `max_usd` (zero allowed),
  `approved_verify`, `approved_cloud_caps`. Only coordinator composition may grant the
  approved command/caps following the relevant user authorization; task prose cannot.
  Coordinator planning may quote caps with dry_run=True; these are advisory, never permission
  to execute. Execution options are produced only after the relevant approvals.
- `CategorySample`: task ID/type, starting tier, final starting-tier pass/fail and creation
  time. Failed verification or a blocking review counts as a starting-tier failure.
- `WorkspaceHandle`: task ID, canonical source root, managed path, branch (None for detached
  work), base commit, read-only flag. A handle alone is not authorization to merge/delete.
- `VerifyResult`: pass flag, exit code or None, timeout flag, duration, raw log directory and
  a failure tail capped at 200 lines/65536 characters. It is not a cloud prompt.
- `BudgetSnapshot`: eligible agents, per-agent rejection reasons and remaining task USD.
- `BudgetTicket`: reservation ID, task ID, globally increasing attempt number, agent/role,
  dispatch local date/hour and reserved USD.
- `AttemptRecord`: task ID/attempt number, role (`worker`, `review`, `tier0`), decision,
  AgentResult, optional verification/review outcome and creation time.
- `TaskRecord`: task ID/root/status/timestamps/text hash/task cap, workspace/decision,
  attempts, summary, known USD plus unknown-cost flag, escalation count, required review and
  its outcome, and a stop reason. It does not embed original task text or transcripts.

`AgentResult.worker_status` is an optional `done|partial|failed` field. Legacy missing status
stays None; all existing adapters now preserve parsed status. `ok` still means the adapter
finished without error, so `ok=True` is insufficient for completion. Worker completion and
review approval require `ok`, `error_kind == 'none'` and `worker_status == 'done'`; reviews
also require a different provider, read-only behavior and no blocking findings. Partial or
unknown status is never approval. FakeOutcome can explicitly script all statuses, including
None for a legacy result.

## Frozen service signatures

All signatures, parameter names and defaults are declared as protocols in `contracts.py`.

```python
# B1: concrete director.policy.Router(config: Config, client: LocalClient | None)
guard(task: TaskSpec, context: RoutingContext, options: RunOptions,
      eligible: Sequence[AgentName]) -> RouteHint
route(task: TaskSpec, context: RoutingContext, options: RunOptions,
      eligible: Sequence[AgentName], history: Sequence[CategorySample]) -> RoutingDecision

# B2: concrete director.budget.BudgetGuard(db_path: Path, config: Budgets,
#                                       *, now: Callable[[], datetime])
preview(task_id: str, estimates: Mapping[AgentName, float | None],
        task_cap_usd: float) -> BudgetSnapshot
reserve(task_id: str, n: int, agent: AgentName, estimate_usd: float,
        task_cap_usd: float, *, role: AttemptRole = 'worker') -> BudgetTicket
settle(ticket: BudgetTicket, result: AgentResult | None, *, started: bool) -> None

# B2: concrete workspace.state.JsonTaskStore(project_dir: Path)
put(record: TaskRecord) -> None
get(task_id: str) -> TaskRecord
list() -> Sequence[TaskRecord]

# B2: concrete workspace.worktrees.WorktreeManager(store: TaskStore)
prepare(repo: Path, task_id: str, readonly: bool) -> WorkspaceHandle
merge(handle: WorkspaceHandle) -> None
discard(handle: WorkspaceHandle) -> None

# B2: concrete director.verify.CommandVerifier(runs_dir: Path)
run(cwd: Path, approved_command: str, timeout_s: float) -> VerifyResult

# B2: concrete telemetry.db.SqliteTelemetryStore(db_path: Path, *, store_text: bool = False)
begin(task: TaskSpec, record: TaskRecord) -> None
record_decision(decision: RoutingDecision) -> None
record_attempt(attempt: AttemptRecord) -> None
finish(record: TaskRecord) -> None
category_history(task_type: str | None, window: int) -> Sequence[CategorySample]
```

`BudgetDeniedError` rejects admission; `RouteUnavailableError` reports that no permitted
route exists. Missing task records raise KeyError. Rejection reasons must be useful and
redacted; do not fabricate a fallback route or success value to avoid an exception.

B3 implements `director.orchestrator.Director`, with keyword-only injected dependencies:
`config: Config`, `router: RoutingService`, `budget: BudgetService`,
`workspaces: WorkspaceManager`, `tasks: TaskStore`, `verifier: Verifier`,
`telemetry: TelemetryStore`, `adapters: Mapping[tuple[AgentName, int], Adapter]`,
`confirm_paid: Callable[[AgentName, float], bool]`,
`summarize: Callable[[str, int, float | None], str]`,
`monotonic: Callable[[], float]`, `now: Callable[[], datetime]`.
No dependency is constructed implicitly and no live services are probed by the constructor.

```python
plan(task: TaskSpec, context: RoutingContext, options: RunOptions) -> RoutingDecision
run(task: TaskSpec, context: RoutingContext, options: RunOptions) -> TaskRecord
```

The coordinator implements runtime/CLI composition later, including adapter construction,
trusted-repo selection, tier-0 answering, cost estimates/approval and shared local admission.
All local work must use the same server and FIFO admission; agents must not create a second
model client/server to bypass contention. The summarizer is local-only, bounded to the given
max_tokens and deadline, with a deterministic bounded fallback. No M4 packer is built here.

## Routing and lifecycle decisions

- Privacy wins over forced tags, availability, budgets and model output. Scan task/context
  text, supplied paths and references found in task text; resolve paths and symlinks. Unsafe
  or ambiguous private references must not silently enable cloud routing.
- Eligibility is the intersection of available adapters, budget preview and privacy policy.
  Budget preview is advisory: reserve rechecks immediately before every actual call.
- A forced tag selects the initial worker only if it survives those guards. Subsequent
  lateral/escalation changes must remain eligible and be recorded with reasons.
- Complexity mapping: 1/2/3/4 -> tiers 0/1/2/3; complexity 5 sets fanout=True. Any risk,
  confidence or sensitive-code bump raises one tier (saturating at 3); the learned category
  floor may add its own single bump. Use the strict spec boundary confidence < 0.5 and
  category failure rate > fail_rate. A history window contains starting outcomes, not every
  escalated attempt. With task_type=None the DB returns at most window samples for EACH type.
- No eligible route raises RouteUnavailableError. A privacy-locked local failure stops;
  it never tries a cloud agent. Local classifier failures use a labeled heuristic.
- Read-only is sticky. Tier 0 is a local answer, distinct from tier-1 local worker dispatch.
  Successful write attempts require the approved verification command; absent approval fails
  closed. Read-only tasks do not run an unapproved verification command.
- Provider errors try unused eligible lateral alternatives before escalation, without
  incrementing escalations. Track visited provider/tier/role choices to prevent loops. Worker
  or verification/review failure consumes an escalation when moving up the ladder, bounded by
  config.max_escalations; never retry indefinitely at the top.
- High-risk success needs an eligible, separately budgeted/read-only DIFFERENT provider.
  Unavailable, partial, unknown, blocking or mutating review stops approval. Keep the task
  diff for diagnosis; do not reset it to hide reviewer mutations.
- Reuse the owned worktree across attempts; resume only matching provider/role/workspace
  sessions. Recheck privacy before each worker or review, including updated failure notes.
- Every terminal path records attempts/budgets/state. Cancellation stops, never becomes an
  escalation or privacy-unlocking fallback. Complexity 5 stops with
  `stop_reason='fanout_requires_m7'`, with no dispatch/reservation/worktree; CLI maps that to
  the existing unbuilt-milestone exit convention.
- Carry one monotonic deadline through classification, worker/reviewer calls and local
  summarization; use the minimum of context.deadline (if supplied) and start+task.timeout_s.
  Clone adapter TaskSpecs with only the remaining timeout; give verification only its
  remaining allowance. Check expiry before reservations/dispatch and never start another
  attempt after it. Filesystem/DB operations must also have bounded waits and cleanup.
- plan/dry_run creates no worktree, reservation, task state, notes or telemetry, runs no
  worker/review/verify command, requests no paid consent and makes no paid call. It may use
  read-only eligibility checks and the supplied local classifier; it never starts a server.

## Persistence and budget semantics

Schema v2 and `telemetry.migrations.migrate_telemetry(connection)` are coordinator-owned.
The helper initializes empty DBs, migrates v1 additively/transactionally, preserves old rows,
rejects unsupported versions/caller-owned transactions, and enables WAL/foreign keys.
SqliteTelemetryStore and BudgetGuard must use it; do not apply v2 schema.sql over v1 and
mistake a user_version update for a migration.

Service constructors only retain configuration; they do not create files, migrate or probe
services. Read-only preview/history must not create a missing DB, change journal mode or
apply migrations. Missing stores have no prior usage/history. If a legacy/inconsistent store
cannot be safely previewed, fail cloud eligibility closed with an explanation; a later
explicit mutating operation initializes/migrates through the coordinator helper.

New tasks metadata: max_usd, cost_unknown and nullable task_text (NULL by default).
New attempts metadata: role and nullable worker_status. budget_reservations has one unique
row per (task_id,n), with agent/role, local dispatch day/hour, reserved/actual USD, started,
status and timestamps. Attempt n spans workers, reviewers and tier 0 within one task.

- Compute effective task cap as the minimum of configured per_task_usd_max and any task/
  run override; zero means no paid dispatch. Never let a later call raise the persisted cap.
- Reject unknown/nonfinite/negative cloud estimates. A coordinator-approved conservative cap
  may supply a reservation estimate for an unknown-price call; task prose/config cannot grant
  approval. Local cost is zero and exempt from cloud call/USD quotas.
- In BEGIN IMMEDIATE, check day USD, hour call count and task cumulative cost including
  reservations, then insert the ticket. Concurrent clients must not both spend the same
  headroom. Unknown leftover reservations are never automatically cleared after a crash.
- Active `reserved` rows hold their USD and one potential call. Started/settled `unknown`
  rows retain reserved USD, but their call is already counted in budget_ledger. Avoid counting
  that call twice. Known settled rows contribute actual USD through the ledger; cancelled
  never-started rows release their reservation. Task totals include all roles.
- Migration flags legacy cloud attempts with NULL cost as unknown, not zero. If legacy
  unknown usage has no bounded reservation and affects the active budget window, fail cloud
  admission closed pending reconciliation; do not invent a refund or an estimate after the fact.
- settle is idempotent. started=False refunds only never-dispatched work. started=True with
  unknown cost retains liability and charges one call; it must not report zero spend. Known
  actual cost can exceed the estimate: record it truthfully, block subsequent calls, and
  report the overrun rather than clipping it to the cap. Native billing caps exist only where
  the adapter supports them; admission controls are not a hard billing guarantee elsewhere.
- Persist neither task text nor prompts/transcripts in default telemetry. Explicit
  store_text=True permits only the designated task_text field. State/notes/logs remain local
  and must not leak secrets into cloud prompts or reports.
- State writes use a real interprocess lock plus temp-file/rename. Managed merge reloads the
  state, verifies handle/path/base ownership, PASSED state and required review approval, and
  preserves the source checkout on any conflict. Never remove/reset foreign or original paths.

## Completion and validation

Coordinator integration adds optional `TaskRecord.verified_fingerprint` for write acceptance:
verification seals the actual content, approval and managed merge compare it again. Missing
legacy fingerprints fail merge closed. `Director.record_fanout(task, context, options,
decision)` is an explicit record-only M7 stop; it never reclassifies or promotes advisory
cloud caps. Managed Git disables configured executable helpers as described in
`m3-integration.md`; these are per-command overrides, not persistent configuration changes.
`RoutingContext.privacy_uncertain` defaults to False and only narrows eligibility; it marks
known workspace changes whose content cannot be completely inspected (for example deletion).
It is a privacy guard input, not classifier context or permission to widen routing.
`RoutingContext.base_commit` optionally identifies the original task tree so the privacy
guard can inspect bounded baseline blobs for changed paths. It defaults to None, is not
classifier input, and does not authorize a Git operation outside the supplied workspace.

The coordinator owns CLI wiring for run/status/merge/discard/dry-run and their integration
tests. Agent components alone do not complete M3. Full acceptance needs fake end-to-end
coverage, combined verification/review and a separately authorized live five-task demo.
No agent starts M4/M6/M7 or records live acceptance as passed without evidence.

Each agent runs `uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src
&& uv run pytest -q`, commits `feat(m3): ...`, and reports built/verified/deviations/dependencies
in at most 200 words. CLI discoveries are sent to the coordinator for shared documentation.
No paid calls, live smoke, downloads, installs, pushes or sandbox weakening are authorized
by an agent assignment. Use fake adapters/server, temporary git repos and isolated DBs only.
