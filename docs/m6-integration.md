# M6 integration and acceptance record

Status: implementation integrated; independent source review cleared; final combined
offline verification passed. Live acceptance remains pending.
User approved telemetry v4/golden YAML v1 and implementation on 2026-12-28. Base is verified
M5 `a870617` (PR23, still unmerged when work began); proposal `3473328`, contract seed `b433cb5`.
Original checkout/untracked files and prior worktree registrations are preserved. Deleted
temporary directories were not pruned/reset; a new integration/m6 worktree was created.
M5 subsequently merged as `a36b5e7`. Integration merge `50a4ffe` reconciles that main base;
its tree is identical to reviewed source `3f56241`.

## Ownership and handoffs

| Owner | Integrated commits | Focused verification |
| --- | --- | --- |
| B1 | 220aee4 |73 cases; Ruff and strict mypy on owned files |
| B2 | aebd0dd, ce3a8bd |125 cases after cancellation/token follow-up; Ruff/mypy |
| B3 | 3806418, 7086414 |72 cases after unconfirmed-token follow-up; Ruff/mypy |

Owned changes were applied to the combined tree without rewriting their branches. Coordinator
owns all shared declarations, migrations, CLI/config/runtime/stat composition, real executor,
compatibility corrections, combined tests, wheel checks and independent review. Exact exclusive
assignments/interfaces are in m6-interfaces.md and tasks/M6-B*.md.

## Resulting behavior

- L3 uses Beta(1,1) priors, actual labeled sample/threshold and complete-cost qualifications,
  expected-cost-per-success ranking and deterministic ties. Exploration is strictly cheaper
  than the deterministic winner, with all qualifications and >50% conservative known budget
  headroom; never on high risk. Policy/forced/tier0/fanout routes bypass L3. Default shadow
  records predictions while L2 acts; explicit existing shadow=false activates guarded choices.
- Candidate pools preserve availability/privacy/category/risk/budget floors. Routes/dry runs
  only read; actual executions record metadata. Verified first-worker learning is idempotent,
  separate by provenance, and missing verification/cost stays unknown. Legacy bandit rows
  remain untouched and are not silently adopted as trusted evidence.
- Additive v4 preserves prior tasks/attempts/cost/context data. Existing v2/v3 budget/history
  readers support read-only planning; writes migrate atomically. M4 measurement reads accept
  current v4, and future schemas remain refused. Older schemas expose no fabricated M6 data.
- Golden YAML is bounded, strict, locally commit-pinned and grants no model/budget/consent
  authority. All verification commands are approved before executor calls. --yes is still
  required for the selected configured agent batch and does not approve repository commands.
- The real executor uses one disposable no-hardlink local clone per case, then ordinary
  owned task worktrees, runtime admission/privacy/review/deadline and budget settlement.
  Config and the approved manifest are pinned; cases cannot be altered/replayed. No automatic
  merge/source writes. Clients/workspaces/clones close on failure/cancellation, and evaluation
  cannot update production learning. CLI stdout contains only bounded result metadata.
- Metrics retain explicit denominators and separate fake/live/unverified groups. Agreement
  excludes cold-start/ineligible fallback. Counterfactual costs are signed estimates, not
  measured savings or proof of unchosen success. Golden accuracy is reference-tier agreement,
  separate from observed verification/pass rate. Missing usage/spend never becomes zero.
- Existing task aggregates use their original snapshot; adaptive groups use a second bounded
  read-only snapshot and are not used in cross-snapshot cost arithmetic. M4 token comparison
  remains intact. Top-level M6 fields use live evidence only; fake groups remain labeled.

## Verification

Seed checks:18 tests plus Ruff/mypy passed. Coordinator's ten-case fake adapter integration
passed using the real runtime, pinned older commits, native verification, untouched original
source/HEAD/worktree registrations, disposed clones, ten recorded case/decision receipts and
zero production learning rows. Cancellation retains budget liability and partial receipts;
changed/unapproved requests are refused before factory execution. Shadow/active wiring and
unknown first-worker verification tests passed.

The first combined run was intentionally stopped after finding an old M4 future-version
check that rejected v4 (6 failed,259 passed before interruption). This is not a verification
pass. The compatibility fix and explicit nonwriting v3 cloud planning regression are included.
Final full-suite/lint/types/wheel results, reviewed source SHA and CI receipts will be recorded
after they complete. No paid agent calls or actual local model inference occurred.

Initial candidate `daf9b57` completed 1926 tests with one outdated schema-table-set expectation
failing; that expectation is updated. Its rebuilt installed wheel passed the offline smoke.
Independent review reproduced two defects: evaluation terminal tasks fed production category
floors despite adaptive learn=False; and a blocking review could invalidate the case receipt,
lose observed cost/usage and stop the next case. Both are corrected with an atomic nullable
tasks.evaluation_run_id tag/exclusion before history windowing and a valid overall-failure
receipt retaining executed task/cost/usage fields. A real-runtime two-case blocking-review
regression checks known cost, continued batch execution and isolated category history. A
post-L3 deadline check and historical v3 schema fixture preserve honest upgrade behavior.
These corrections were submitted for combined re-verification and exact-source re-review.

Final independent read-only review cleared exact source
`3f56241f8154db0650a4bb4b4bfd41bab95c3bfa` with no remaining actionable findings. The reviewer
independently exercised both blocked-review cases (known .246 total cost and observed usage),
pre-dispatch immutable evaluation tagging, excluded history with an older production row
still selected at window=1, preserved global budget accounting and no adaptive learning.
Their 14 focused migration/wiring/cancellation checks passed; HEAD/worktree were unchanged.
The corrected installed wheel also passed the full offline smoke again.

The post-review suite had 1928 passing tests and one obsolete historical-schema fixture
derivation failure. That fixture now reads preserved telemetry_v3.sql instead of deriving a
historical layout from current DDL. The final complete rerun passed **1929 tests in 112.77s**;
Ruff formatting/lint passed (309 files), strict mypy passed (160 source files), git diff
--check passed, and the rebuilt installed-wheel smoke passed. Source remains identical to
the cleared revision. Final-head Ubuntu/macOS CI receipts will be recorded in
the integration/m6 pull request before it is marked ready.

Initial final-head CI run 52344952638 found two color-sensitive assertions in the new CLI
tests: Rich ANSI sequences split flag names. The tests now strip ANSI before asserting
semantic output and force color locally to reproduce the CI mode. This correction changes
tests/documentation only; the cleared application source remains unchanged. Final-head CI
results are recorded in [PR #24](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/24)
after completion. The forced-color CLI regression subset passed all 11 cases locally.

## Pending live acceptance and consent

- M6: approved ten-task actual eval batch, exact code/repo/CLI/model versions and machine,
  verification results, measured/unknown spend and routing metrics. Offline fake runs do not
  pass this criterion. Approve the model/account-backed batch and caps, plus verification
  commands. Downloads/tool installs/image pulls/service activation need separate consent.
- M5: actual Finder/Raycast registration, unrelated fresh-clone/backend open, interactive
  Claude MCP delegate and live browser dashboard remain pending under m5-integration.md.
- M4 live five-task comparison, M3 live five-task demonstration and every pending Phase B
  item remain open; see phase-b-acceptance.md. Qwen3.5 evidence does not satisfy Qwen4.

No live acceptance is passed by implementation approval. No new dependency, global install,
model/image download, GUI registration, persistent service change or sandbox relaxation was
performed. Stop after M6; M7 needs another go.
