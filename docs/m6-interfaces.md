# M6 proposal: adaptive routing and evaluation

Status: telemetry v4, golden YAML v1 and M6 implementation approved by the user's go-ahead
on 2026-12-28. The coordinator publishes a contract seed before parallel component work.
Prepared on M5 head `a870617`; PR #23 is still open. Do not merge it or rewrite main as part
of preparation. A seed may stack on verified M5; reconcile with merged M5 before final M6
integration/merge and keep the dependency explicit until then.
M5 exact-source review cleared `a2fee98`; its offline/live distinction remains unchanged.

## Scope and sequencing

M6 adds the Beta-table meta-router, verified-outcome learning, bounded golden evaluation,
shadow agreement and estimated counterfactual reporting. No boosted model, fan-out, new
provider, model download, automatic week-based activation or background service is included.
Use existing meta_router settings and existing eval --golden/--yes flags. No new dependency.
Default shadow=true keeps the L2 route authoritative. An explicit existing shadow=false
configuration may activate eligible L3 choices; all ordinary runtime guards still apply.

1. Approve this proposal, including v4 and golden YAML v1.
2. Coordinator confirms the M5 base, publishes typed declarations/DDL/migration tests in
   one contract seed and supplies its exact SHA. Agent prompts are blocked until that seed.
3. B1/B2/B3 implement only their disjoint ownership, using injected fake services in tests.
4. Coordinator wires routing/outcomes/CLI/stats, verifies the combined source and installed
   wheel, obtains independent review, fixes findings, records CI and stops after M6.
5. Actual ten-task eval and all earlier live checks need separately scoped authorization.

## Exclusive ownership

| Owner | Writable production paths | Writable test paths |
| --- | --- | --- |
| B1 | director/meta_router.py; director/meta_math.py; telemetry/bandit.py | tests/unit/test_m6_meta_*.py; tests/unit/test_m6_bandit_*.py |
| B2 | eval/golden.py; eval/runner.py; eval/validation.py; eval/render.py | tests/unit/test_m6_golden_*.py; tests/unit/test_m6_eval_*.py; tests/integration/test_m6_eval_runner.py |
| B3 | reporting/adaptive.py; reporting/adaptive_render.py; telemetry/adaptive_metrics.py | tests/unit/test_m6_metrics_*.py; tests/integration/test_m6_metrics.py |
| Coordinator | All other paths, including contracts/private declaration modules; all DDL/migrations; config; CLI/commands; existing Router/Director/runtime; reporting/stats.py, stats_data.py and dashboard.py; package __init__.py files; shared fixtures/docs/tasks; integration tests not assigned above; dependencies/CI | Shared contract, migration, privacy/consent/cancellation, CLI and combined-system checks |

Paths not explicitly assigned are coordinator-owned. No agent edits another owner's code,
existing shared test fixtures, contracts, schema, CLI or config. New helper modules outside
the allowlist require coordinator assignment. Modules should remain under roughly400 lines.
Agents import all shared records/protocols from agentstack.contracts, never redefine them.

## Proposed shared declarations

Coordinator adds _adaptive_models.py, _adaptive_ports.py, _eval_models.py, _eval_ports.py,
re-exported through contracts.py. Existing protocols remain source-compatible; new services
are injected rather than adding required methods to every fake RoutingService/TelemetryStore.
Models are frozen extra-forbid records with finite bounded numbers, strict booleans and
bounded collections. Time is aware UTC; costs/tokens/outcomes are nullable when unobserved.

Adaptive records:

- BanditCell: task_type, complexity(1..5), agent, successes, failures, known_cost_samples,
  unknown_cost_samples, known_cost_total_usd. alpha=1+successes and beta=1+failures are derived;
  mean_cost_usd is None with no known costs. No prior is an observed sample.
- AdaptiveCandidate: agent, tier(1..3), cell or None. Coordinator supplies the already guarded
  candidate set and actual provider tiers; model text cannot create eligible agents.
- MetaRequest: baseline RoutingDecision, candidates, budget_headroom_fraction or None,
  evidence partition. Baseline classifier supplies task_type/complexity/risk. No task text.
- MetaChoice: chosen agent/tier, baseline agent/tier, shadow, explored, eligible,
  predicted_success or None, estimated_cost_usd or None, expected_cost_per_success_usd or
  None, bounded fixed reasons. Eligibility and shadow are separate: a recorded prediction
  never authorizes an action.
- LearningOutcome: task_id, created_at, evidence(fake/live/unverified), task_type, complexity,
  initial agent, success(bool or None), known task cost or None. Unknown labels never become
  failures, unknown costs never become zero. Coordinator derives outcome/provenance from
  owned terminal task/attempt/verify/review records, not request text or adapter assertions.
- AdaptiveObservation: task_id, created_at, evidence, baseline agent/tier, proposed agent/tier,
  eligible/shadow/applied/explored flags, routing_duration_s, estimated baseline/shadow costs
  or None. Cold-start/disabled/ineligible fallback is not an eligible prediction.
  No task text, paths, sessions, summaries or transcripts.

Interfaces (Sequence/Callable are from collections.abc; types come from contracts):

```python
class BanditStore(Protocol):
    def cells(self, task_type: str, complexity: int, *, evidence: EvidenceKind = "live"
              ) -> Sequence[BanditCell]: ...
    def record(self, outcome: LearningOutcome) -> None: ...

class MetaRoutingService(Protocol):
    def choose(self, request: MetaRequest) -> MetaChoice: ...

class AdaptiveMetricsStore(Protocol):
    def record_decision(self, observation: AdaptiveObservation) -> None: ...
    def record_run(self, run: GoldenRunRecord) -> None: ...
    def record_case(self, case: GoldenCaseResult) -> None: ...
    def snapshot(self, since: str = "7d") -> AdaptiveMetricsReport: ...
```

B1 exports MetaRouter(settings: config.MetaRouter, *, random_value: Callable[[], float]) and
SqliteBanditStore(path: Path). MetaRouter.choose is pure: no I/O, model calls, state writes
or reservations. Randomness is explicitly injected and validated in[0,1). SqliteBanditStore
uses the shared Database; construction/read cannot create files or migrate the source.

B3 exports SqliteAdaptiveMetricsStore(path: Path, *, now: Callable[[], datetime] | None=None),
summarize_adaptive(observations, runs, cases) -> AdaptiveMetricsReport and
render_adaptive(report) -> str. Shared models carry explicit observed/eligible counts,
denominators, exclusions and separate evidence groups; None remains unavailable.

## Routing and learning invariants

- Bypass L3 for policy/forced routes, tier0, fan-out, missing classifier or disabled setting.
  The coordinator computes the candidate pool after privacy, category/risk floors and budget
  eligibility. Every candidate must be at or above the final L2 tier. Never widen it.
- Posterior mean p=(successes+1)/(successes+failures+2). Qualify only with min_samples actual
  labeled outcomes, p>=success_threshold and complete known costs for those outcomes. A
  missing or partial cost history cannot win by appearing free. Known local zero is valid.
- Minimize mean_cost/p. Stable ties prefer the baseline, then agent name. If no candidate
  qualifies, return baseline. Never lower a hard tier floor or replace an explicit choice.
- Exploration obeys the same eligibility, sample/threshold/cost rules, requires a strictly
  cheaper eligible candidate, random_value<explore_rate and strictly>50% headroom. Unknown
  headroom, risk=high, zero rate, or no cheaper candidate means no exploration. No implicit
  permission to explore below the L2 floor. Shadow mode only records what would be chosen.
- One learning observation per original task, using its initial worker. Success requires
  verified completion with no escalation/replacement worker and no blocking required review.
  Explicit worker/verification/review failure is failure. A successful-looking read-only or
  tier0 reply without verification is not a verified success; unknown remains unknown.
  Never treat review calls as independent worker successes or learn twice from finish/merge.
- Per-task cost includes observed worker/review/fallback costs; any unknown component makes
  that observation's cost unknown. Keep provenance partitions separate. Production reads
  live evidence only; fake/unverified data cannot train live decisions. Eval has an isolated
  training store and cannot feed its repeated cases into production learning by default.
- Duplicate identical observations are idempotent. Conflicting same-task records are refused
  without corrupting prior data. No learning or reservations during route/dry-run previews.
- Unknown-label rows remain auditable but contribute neither outcomes nor cost samples to
  cells. For labeled rows, known_cost_samples+unknown_cost_samples=successes+failures.
  Coordinator supplies conservative headroom across applicable task/provider limits; if
  any required limit cannot be evaluated, exploration receives unknown headroom.

## Proposed telemetry v4 (coordinator only)

Add four metadata-only tables without dropping/relabeling existing rows:

Review correction: also add nullable tasks.evaluation_run_id referencing evaluation_runs.
Telemetry sets it atomically at begin, refuses identity changes, and production category
history excludes tagged tasks before windowing. This isolates both M3 category-floor and
M6 adaptive learning while global budget accounting still includes evaluation spend.

| Table | Identity and content |
| --- | --- |
| adaptive_outcomes | task_id PK/FK tasks; created_at, evidence, task_type, complexity, agent, nullable success/cost, validated payload_json |
| adaptive_decisions | task_id PK/FK tasks; created_at, evidence, validated AdaptiveObservation payload_json |
| evaluation_runs | run_id PK; created_at, evidence, manifest_digest, repo_hash, status and validated metadata payload_json |
| evaluation_cases | (run_id,case_id) PK/FK evaluation_runs; task_id nullable/FK tasks, validated GoldenCaseResult metadata payload_json |

Bandit cells are derived from unique provenance-aware adaptive_outcomes; do not reuse the
old, unprovenanced bandit rows as trusted samples or silently reset them. Old bandit rows are
preserved. No extra materialized training cache is needed in M6. Bound all reads/populations
and fail explicitly instead of silently truncating. Writes use short atomic transactions.
Version1..3 migrations preserve existing task/cost/context records; read-only stats supports
older schemas without writing sidecars or migrating. A future schema is refused safely.
Bandit/metrics reads from an older schema expose no M6 observations, rather than treating
legacy rows or absent tables as measurements. Writes migrate through the coordinator path.

## Proposed golden YAML v1 and runner boundary

CLI remains eval [--golden path] --yes; default .agentstack/golden.yaml in the current repo.
One local repository per run; no remote URLs, automatic fetches or cross-repository targets.
Pin each case to a full locally resolvable commit hash, not a mutable ref or executable ref.

```yaml
version: 1
cases:
  - id: small-bug
    task: Fix the documented bug in example.py.
    repo_ref: "<full local commit SHA>"
    verify: "uv run pytest -q tests/test_example.py"
    cheapest_tier: 1
    readonly: false
```

Bounds: manifest<=512KiB,1..100 cases, unique IDs<=80 ASCII identifier characters, task<=16KiB,
verify<=4KiB, tier0..3, strict booleans, extra keys forbidden. Use safe YAML with duplicate
key/alias/custom-tag rejection; reject malformed shapes, NULs and traversal-like IDs. Parse
the entire batch before worktree creation or dispatch. Resolve refs without shell evaluation.
Manifest fields cannot set agents, prices, consent, budget caps, model IDs or evidence labels.

Coordinator publishes GoldenCase, GoldenSet, GoldenRunRecord, GoldenCaseResult,
GoldenExecutionRequest, GoldenExecutionResult and GoldenEvaluationReport. Results contain
case/run/task IDs, evidence, status, initial/final tier, verified pass(bool or None), known
cost/unknown flag, observed token counts or None, durations and bounded fixed error codes.
No task text, verification output, paths or transcripts in telemetry/report exports.

```python
class GoldenExecutor(Protocol):
    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult: ...

class GoldenEvaluationService(Protocol):
    def run(self, suite: GoldenSet, *, run_id: str,
            execute: GoldenExecutor, approve_verify: Callable[[str], bool],
            record_run: Callable[[GoldenRunRecord], None],
            record_case: Callable[[GoldenCaseResult], None]) -> GoldenEvaluationReport: ...
```

B2 exports load_golden(path: Path) -> GoldenSet, GoldenRunner and render_eval(report) -> str.
Frozen constructor: GoldenRunner(*, repo_hash: str, evidence: EvidenceKind = "unverified",
now: Callable[[], datetime] | None = None). Run identity/evidence is supplied by trusted
composition. record_run inserts running then legally advances to one terminal status;
immutable run_id/created_at/evidence/manifest_digest/repo_hash/total_cases cannot change.
All exact result fields/defaults are in the seed's public contracts; methods above remain
unchanged. Metrics groups are AdaptiveMetricsGroup records within AdaptiveMetricsReport.
The runner validates the whole suite and obtains fresh approval for each distinct verify
command before execute. --yes authorizes the selected paid batch within existing configured
caps; it is not implicit approval of arbitrary repository commands. Without verification
approval, fail before dispatch. No auto-merge, source edits, shell expansion or source reset.
Noninteractive missing approvals fail closed. Runtime budget/privacy/review/deadline guards
remain authoritative. Coordinator's executor creates a fresh owned worktree per case, pins
the exact approved ref/manifest/config, discards owned artifacts safely in finally, closes
clients and settles reservations on cancellation. It does not trust config from an unapproved
ref. Abort cancellation before the next case and retain truthful partial results.

Runner constructor performs no probing or I/O. Tests inject GoldenExecutor and callbacks;
it must not instantiate real adapters, bypass the runtime or import coordinator CLI wiring.
B2 depends on the seed only; coordinator supplies real execution. B3 depends on seed records,
not B2 implementation, so all three can work independently after the seed is published.

## Reporting and acceptance

Agreement uses eligible comparable baseline/proposed agent+tier pairs only, with an explicit
count. Disabled/cold-start fallback rows are excluded and counted as exclusions.
Counterfactual costs use recorded cell means at decision time, label estimates, keep signed
differences, and never claim measured savings or proof that the unchosen route would pass.
Latency p50/p95 uses recorded finite monotonic route durations and a documented quantile
rule. Routing accuracy means agreement with the supplied cheapest-known-passing tier label;
over/under-routing compares initial tier to that reference, not a claim of globally optimal
cost. Include failed executed cases in routing metrics when their initial route is known;
exclude undispatched/skipped cases and show counts. Verified pass rate and spending are
separate. Unknown costs/tokens stay unknown. No denominator means None, never0%.
Render fake/live/unverified groups separately. Existing M4 comparisons/M5 stats stay intact.

Offline acceptance: deterministic bandit math and boundaries, duplicate/concurrent learning,
provenance isolation, malformed/hostile manifests, refusal without worktrees/reservations/
dispatch, a ten-case
fake-executor run with mixed outcomes and unknown costs, cancellation/cleanup, migration
preservation, read-only metrics and end-to-end fake CLI/runtime integration. Required full
verify command, installed-wheel checks and independent exact-source review must pass.
CI tests these injected components; it must not run a real golden evaluation or agent call.

Live acceptance: eval --yes on an approved ten-task golden set, exact code/repo/model/CLI
versions, machine, configured caps, observed/unknown spend, verification and metrics evidence.
Requires specific live/model/account-backed batch approval; downloads/installations/services
need separate consent. M5 launcher/backend/Claude-MCP/browser checks, M4 comparison, M3 demo
and the Phase B register all remain pending. Preparation and implementation go do not pass
or authorize those checks. Stop at M6; M7 needs a subsequent go.
