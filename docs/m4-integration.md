# M4 integration and verification

Recorded 2026-12-12. Status: implementation integrated; combined offline verification passed;
**independent review cleared; live acceptance remains pending.** This record does not establish measured
live token savings or complete M4 milestone acceptance.

## Integrated behavior

- Content-aware repository maps use Python AST and installed JS/JSX/TS/TSX Tree-sitter
  grammars, bounded local purposes and incremental, checksummed project caches. Selection
  returns digest-bound paths/line ranges with reasons through bounded safe ripgrep.
- Eight-section briefs preserve authoritative requirements, carry explicit counting
  provenance and remain within 1500 counted tokens and 6000 UTF-8 bytes. The default UTF-8
  byte upper bound is conservative, not a provider measurement or installed tokenizer.
- Immutable brief candidates are adopted by atomic context CAS in the existing state.json
  lock. Lifecycle updates preserve concurrent context changes. Composed nested records are
  revalidated before storage; sticky privacy and revision ordering cannot be overwritten.
- Real runs hand workers/reviewers an updated brief pointer and task, never a prior
  transcript. Tier-0 local answers read the bounded rendition without tool access. Dry runs
  do not construct maps, create context files or record observations.
- Session bindings stay local and match task, provider, role, canonical workspace, resolved
  model/CLI and privacy scope. Unknown/default CLI or model identities fail closed; actual
  default cloud identity resolution is not invented. Runtime callers may inject verified
  identity mappings. Fake adapter identities are explicit and stay labeled fake.
- Raw results, failure tails, map paths/purposes and the current rendition pass privacy
  checks before compression and each dispatch. A detected exclusion stays local even if
  a later summary looks public.
- Delivery/read I/O uses anchored nofollow directory descriptors. Owned brief bytes have an
  independent adopted digest; source fingerprints exclude only that owned rendition.
  Merge stages explicit source paths and rejects managed artifacts throughout introduced
  history, including a brief committed and later deleted. The exact checked tip is merged.
- SQLite v3 adds metadata-only context observations, preserving v1/v2 data transactionally.
  Records contain hashes, execution identities, outcomes and counts, without prompts,
  briefs, transcripts, source paths or provider session IDs.
- Existing stats --since displays recorded baseline/brief pairs, reported input+output plus
  local packing overhead and signed differences. Unknown, partial, failed, duplicate,
  missing and provenance-mismatched pairs cannot produce aggregate savings. Config plus
  effective execution options/limits, readonly and review requirements enter provenance.
  Fake evidence cannot become live evidence, including interrupted calls.
- Stats reads stable bounded DB/WAL bytes through a private transient copy, then removes it.
  It never creates/migrates a durable source database or changes source sidecars; committed
  uncheckpointed WAL data remains visible. Unstable snapshots fail closed. Invalid payload
  errors omit raw validation inputs. --web remains M5, exit 3.

## Component handoffs

B1 6031505 + 99d1775: maps, native symbols, incremental cache and hardening.
B2 6176623 + 63b4420: briefs, scoped state and real persistence tests. Its final save-boundary
validation change and four regressions were recovered from the interrupted B2 worktree and
integrated without discarding or changing that worktree.
B3 7e9a535 + 979d1e3: bounded selection, honest comparisons and real B1 integration tests.
Coordinator owns all shared contracts, SQLite v3/state stores, services, lifecycle/session/
privacy/artifact delivery, CLI, combined tests, packaging and review fixes.

## Review corrections covered by regression tests

- Nonblocking cache reads reject FIFOs; symbols redact recognized secrets; computed JS
  names cannot copy expression bodies; Git capture has a hard combined output cap.
- Failure summaries obey actual counted-token limits for multilingual content.
- Cancellation and completed group leaders cannot leave tool descendants running.
- Directory replacement cannot redirect delivery outside the worktree. Intermediate
  artifact commits cannot leak into merged source history.
- Local missing/partial usage stays unknown across every tool turn; successful retries
  do not hide unknown consumption of earlier attempts. No missing output count becomes 0.
- Readonly/unverified and writable/verified runs cannot compare as equivalent experiments.
- Malformed context composition cannot corrupt saved state. Malformed measurement text
  cannot appear in stats error output. WAL reads cannot create source sidecars.
- Independent exact-source review found four additional issues: cache parent replacement,
  inventory parent replacement, missing terminal-failure brief adoption, and measurement
  base changing after worker commits. Cache/inventory/storage/delivery now anchor directory
  descriptors; final failures adopt bounded findings; measurements pin the starting base.
  Each finding has a regression. Focused exact-source re-review cleared the final source below.
- Re-review also covered source HEAD advancing before workspace creation. Measurements
  prefer the actual workspace base; the captured source base applies only without a
  workspace. Worker commits still cannot change that recorded starting base. Different
  actual bases are reported as incomparable, with both timing cases covered by regressions.

## Verification

Final combined offline suite after review corrections: **1349 passed in 97.69 seconds**.
Ruff format/check passed (217 files), strict mypy passed (116 source files), and
git diff --check passed. Existing project-local
locked tools were used with PYTHONPATH=src, without dependency changes. Fake-loopback tests
ran with OS permission to bind localhost; production sandbox settings were unchanged.
Independent read-only review cleared exact source **fcdcfd0d93914830204a1eb2381e2f1ca335ee9e**:
no remaining actionable findings in the reviewed M4 changes. All six focused regressions
passed; the reviewer confirmed the four earlier fixes and actual-workspace-base precedence.
HEAD and worktree were unchanged. The reviewer did not rerun the full suite or wheel checks;
those are the coordinator's separate verification evidence above.
Installed-wheel smoke has passed outside the source repository: public protocol annotations,
legacy worker schema, schema-v3 SQL asset, native TS parser, real fake-adapter task lifecycle,
brief adoption/delivery, source-only merge and read-only fake-labeled stats.

Upstream main `56456a8` merged the original B1/B2 and seed through PRs 19–21. Integration
reconciled that ancestry in `a1693a0`, preserving the already-tested `2ec6b61` tree exactly
(`4608f37997ae041ab24385efd3803db3e394a55d`). The four subsequent review corrections are
verified by the final suite above. PR 22 already exists for integration/m4 and will be
updated with the completed runtime/stats scope. CI run links and final statuses are recorded
in [PR 22](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/22). Ubuntu and macOS
passed on 95e85d5 before the final base-precedence correction; that older run is not claimed
as evidence for a newer revision. The final documentation closeout changes no source/tests.

Five synthetic same-task pairs exercise the complete lifecycle and exact arithmetic. They
are fake evidence, not live savings or milestone acceptance.

## Pending live acceptance and consent

- M4: the same five distinct tasks, baseline versus brief, in fresh independent worktrees/
  sessions/caches, matching actual base/config/execution provenance, successful verification/
  review and actual reported provider counts including local packing overhead. Requires a
  separately approved live batch with models, estimates/caps and scope specified.
- M3: the five-task live routing/escalation/review/merge demonstration remains pending.
- Phase B: actual Qwen4 on suitable hardware, CUDA/vLLM, llama.cpp, final-source cloud/local
  adapter smoke, missing real CLI fixtures and persistent-service lifecycle remain pending.
  Exact evidence and consent requirements remain in phase-b-acceptance.md. Earlier Qwen3.5
  evidence does not satisfy Qwen4; the memory guard is never bypassed.

No paid/account-backed agent calls, live model inference, model downloads, image pulls,
global installs or persistent service changes were authorized or performed in this M4 work.
They require specific consent; an implementation go does not supply that consent. No M5+
implementation is included.
