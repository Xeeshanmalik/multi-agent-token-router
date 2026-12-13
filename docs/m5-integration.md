# M5 integration and acceptance record

Status: implementation integrated; review fixes and combined offline verification passed;
independent source review cleared. Live acceptance is pending. Base is merged M4 `92c24da`
(PR22); shared seed `171d84d`.
The original source checkout and previous worktrees are preserved.

## Scope and shared ownership

B1 owns guarded project initialization and generated launcher scripts. B2 owns Rich shell
and bounded stdio MCP. B3 owns read-only aggregate reporting and loopback dashboard.
Coordinator owns shared surface/stats contracts, CLI/config/telemetry schemas, runtime facade,
progress callbacks, backend/open wiring, egress policy, integration/wheel checks and review.
Exact interfaces/paths are in m5-interfaces.md and tasks/M5-B*.md.

No new command flags, config keys, schema migrations or dependencies are planned. Schema v3
continues unchanged. Stats with no recorded latency, golden accuracy/over-routing, L2/L3
agreement or explicit priced Claude baseline shows unavailable evidence. M6 collection and
adaptive/evaluation work is not silently claimed by M5 aggregates.

## Integrated behavior

- init plans supported changes without executing project code. Existing custom content,
  convention files, other MCP servers and user settings are preserved. Verify candidates
  are confirmed before fresh writes; absent verifier requires explicit read-only-only setup.
  Applying stale, unowned, symlinked or composed invalid plans fails safely.
- Actual Claude project config uses mcpServers.director with agentstack/mcp, as verified from
  installed CLI help and primary documentation. Initialization does not add global trust or
  approve client server configuration. Generated setup files remain for user review/commit.
- open initializes the selected repository, starts the existing backend path with download/
  memory/consent guards, then opens the shell. up --detach stays detached; ordinary up opens
  shell only after readiness. No automatic source commit or merge is performed.
- install-launchers generates only project-local scripts. Folder/executable paths are quoted;
  a Terminal is used so interactive shell/approval input is available. Finder/Raycast setup
  comments are included, but no OS registration or AppleScript is run by this development.
- Shell and MCP use the same typed facade. It reuses runtime authorization, budget, privacy,
  verification/review and workspace merge seals. Tool text/arguments cannot approve a call,
  choose another repository, inject verification or raise a spending cap. Progress contains
  bounded status/route metadata rather than raw model transcripts.
- MCP supports negotiated stdio initialization/tools and optional form elicitation. Only a
  current matching human response with accept plus literal true authorizes an action. No
  form support, decline, timeout, EOF or invalid response fails closed. stdout is protocol
  only. No HTTP MCP, background tasks, SDK installs or secret-collecting forms are added.
- MCP output is an external egress boundary. Private/uncertain task text, brief content,
  paths and summaries remain local. Local terminal views redact recognized secrets. No
  provider session IDs are exported. Client cleanup remains in runtime finally blocks;
  the stdio entrypoint translates SIGTERM into interrupt cleanup.
- Stats includes tasks created in the requested window and all their logged attempts,
  preserving unknown token/cost evidence and unlogged outstanding-admission warnings.
  Known spend remains partial when needed; no denominator means no rate. Daily configured
  budgets are not presented as remaining headroom across a multi-day reporting window.
- M4 comparison arithmetic/evidence labels remain visible; estimates do not become measured
  savings and fake data cannot pass live acceptance. DB/WAL reads create no durable source
  sidecars, perform no migration and never call a model. Dashboard is GET-only, fixed to
  127.0.0.1 with bounded inputs/output and Host/Origin checks, without external assets.
- Generated exact CLAUDE/GEMINI -> AGENTS links no longer falsely lock every initialized
  project to local. Both current and immutable historical targets must be regular, bounded,
  byte-matched and pass raw privacy checks. Paths remain in the ordinary guard. Arbitrary,
  outside, broken or private convention links still fail closed; no sandbox setting changed.

## Verification

All three agents handed off complete owned files without final commits after interrupted
per-agent full-suite requests. Their worktrees remain intact; coordinator integrated copies
and owns the authoritative combined verification. Confirmed pre-integration checks: B1 48
focused tests, B2 94 plus three real-facade cases, B3 60 focused tests; no interrupted full
suite is counted as a pass.

Initial combined offline suite at `8b130c4`: 1582 passed in 102.49 seconds; first corrections
at `34521ab`: 1627 passed in 101.13 seconds. After the final cancellation corrections:
**1638 passed in 102.02 seconds**. Ruff format/check passed (273 files); strict mypy passed
(142 source files); git diff --check passed. Unit/integration tests
use fake adapters/loopback servers and temporary repos only. Production sandbox settings
were unchanged; the test invocation had OS permission for fake loopback binds.

Offline-built isolated installed wheel passed public annotations, four-key worker schema,
schema v3, CLI init/MCP config/native links, generated launcher files, guarded fake cloud
delegate, stdio/status, shell exit and read-only fake-labeled stats. No launcher script or
actual model/client task was run. The wheel was rebuilt and this smoke repeated after both
review-fix rounds, with a connected MCP input held open until its response.

Independent review of `8b130c4` reproduced three findings, all addressed with regression
tests: active MCP cancellation/EOF now reaches cooperative runtime cancellation and native
process-group cleanup; spend reconciles logged attempts and settled admissions without
double counting, preserving unknown token evidence; valid TOML with malformed metadata
shapes now produces bounded warnings rather than an AttributeError. Cancellation tests
include the real facade/Director/native runner, task cancellation state, FIFO waiters,
wrong/stale request IDs and late-success suppression. No asynchronous thread termination
or sandbox relaxation was introduced.

Re-review of `34521ab` cleared the spend/metadata changes but reproduced three adjacent
cancellation gaps: built-in tool subprocesses ignored the request signal; stdout writes held
the cancellation state lock under backpressure; and interruption between budget reservation
and dispatch could leave an unstarted ticket held. The built-in runner now checks before
spawn, during polling and between tool phases; all post-reservation preparation is guarded
with not-started settlement. A bounded single output writer avoids state-lock I/O and lets
cancellation/EOF or a five-second output deadline unwind caller-thread cleanup. Already
started OS writes cannot be retracted; abandoned connections start no further write/flush.
Focused native/budget tests passed 94 cases and MCP tests passed 92 cases. The combined suite
and rebuilt installed-wheel smoke passed again after these corrections. Earlier CI at
`34521ab` passed on Ubuntu/macOS
([run](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/49072558007));
that result does not cover the subsequent corrections.

Final independent read-only review cleared exact source
`a2fee98fc1871157cfe04c0a28c66d5aec82b929` with **no remaining actionable findings**.
The reviewer independently reproduced prompt built-in cancellation (~58 ms), not-started
reservation settlement without adapter dispatch, and cancellation/cleanup under blocked
stdout with no subsequent flush. Their 49 focused regression tests passed; HEAD and
worktree remained unchanged. The closeout after this source changes documentation only.

CI for the source candidate is
[run 49073912124](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/49073912124).
The final documentation-head Ubuntu/macOS checks and their conclusions are recorded in
[PR #23](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/23) after they finish;
the PR remains draft until those checks pass. CI and source review are offline verification,
and do not establish live milestone acceptance.

Focused coordinator tests cover
route without durable state, approval decline without dispatch, real task progress/brief/
status/merge, private MCP egress blocking, CLI forwarding/up-detach, fresh-clone open with a
fake backend/real init+shell+runtime, default approval decline, and current/historical native
convention privacy cases. Live setup acceptance is not inferred from these fixtures.

## Live acceptance and consent

- M5 Finder Quick Action / Raycast hotkey into the Director shell: pending. Requires user
  approval for any actual GUI/OS launcher registration or configuration change.
- Fresh unrelated clone, actual selected backend and open end-to-end: pending. Fake adapters
  and a mocked backend do not satisfy this live criterion. Authorize the machine/model batch;
  weight downloads, tool installs or service activation need their specific consent.
- Interactive Claude Code loading the project MCP server and calling director.delegate:
  pending. CLI version/help and fake stdio tests are protocol evidence only. Approve the
  actual account-backed call batch, model/cap and any verification/merge actions separately.
- Live dashboard/browser smoke: pending; loopback handler tests are offline implementation
  evidence, not a claim of a user-run session.
- M4 live five-task baseline/brief comparison, M3 live demo and all PhaseB checks remain
  pending under their existing registers. Earlier Qwen3.5 evidence does not satisfy Qwen4.

No paid/account-backed calls, actual model inference, model/image downloads, global installs,
launcher registration or persistent service changes are authorized by implementation go.
No test result will be substituted for these live acceptance checks.
