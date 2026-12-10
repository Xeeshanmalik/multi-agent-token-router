# M3 combined integration

Recorded 2026-12-10. **Code integrated on the review branch, offline verified, independent
review cleared; live acceptance pending.** Passing fake tests does not establish the
five-task live demonstration. [PR #18](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/18)
is open for merge; this handoff does not merge it or advance to another milestone.

## Final source and verification receipts

Final reviewed source: `c87bdc1f3319e92abc8701c909ab6979f8759b35` on `integration/m3`.
The independent reviewer reported **no remaining actionable findings** at that exact commit,
independently passing **47 focused regression tests in 5.24 seconds**. The reviewer checked
reused original blobs, token-bearing historical filenames, the permitted public-history
control, both sides of task-local changes and bounded/fail-closed history inspection. The
reviewer made no edits and did not rerun the full suite, wheel checks or CI. Earlier blocked
review commits remain blocked; their passes are not substituted for this exact-source result.

Coordinator verification of that source:

- **912 offline tests passed in 66.09 seconds**; Ruff format/check passed (147 files), strict
  mypy passed (79 source files), and `git diff --check` passed.
- Built and installed its wheel offline in an isolated temporary target. From outside the
  source repository, verified packaged imports/assets/migration/CLI, a fake plan/run/verify
  lifecycle, fingerprint-collision refusal, approved merge, and task-history cloud refusal.
- Final source CI passed on both platforms:
  [Ubuntu](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/48494651566/job/148973819033)
  completed 2026-12-10 07:20:41 UTC;
  [macOS](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/48494651566/job/148973818802)
  completed 2026-12-10 07:22:30 UTC. These jobs run lint, typing, the full fake/offline suite
  and installed-wheel asset checks.

The closeout after this source changes documentation only. No paid/live agent or model calls,
model downloads, image pulls, global installations or persistent service changes were used.
All outstanding live checks and their required consent remain explicitly pending below.

## Baseline and reconciliation

Refreshed upstream `main` is `079cce6`, including B2 PR #14, B1 PR #15, B3 PR #16 and
the combined contracts PR #17. The original seed `e28c149` is an ancestor. The isolated
`integration/m3` branch fast-forwarded to that baseline; no component commits were replayed.
The original checkout and its untracked `tasks/` were preserved.

## Runtime and command behavior

- `run` composes B1 routing/classification, B2 budgets/state/worktrees/verification/telemetry,
  and B3 lifecycle/escalation/lateral fallback/independent review. Config still loads defaults,
  global configuration and project `agentstack.yaml` in the existing precedence order.
- Runtime connects to an already-running configured local backend. It never starts a server,
  downloads weights, switches the served model or installs anything. No fitting local profile
  leaves a cloud-only runtime. The router can use its labeled heuristic if local classification
  fails. An unavailable local-only route stops without unlocking cloud.
- Tier 0 is a structured, tool-free local answer. Tier 1 prefers an installed, healthy Qwen
  Code worker and otherwise uses the built-in worker. Classification, tier-0 answers, built-in
  turns and summarization share one client/FIFO gate. External Qwen holds that same gate for
  its entire call; queueing reduces its remaining timeout. Owned clients close on all exits.
- `--dry-run` prints the route and a conservative reservation quote. It requests no consent,
  dispatches no worker/reviewer/verify command, and writes no worktree, task state, notes,
  telemetry or reservation. Preview options carry `dry_run=True`, so passing them directly to
  Director.run cannot grant paid execution. Quoted cloud caps are advisory until authorization.
- Before a write run, the configured verification command must exist and receive explicit
  approval. Task prose cannot supply it. A separate cloud batch approval covers the named
  eligible providers, fallback/review and the effective task cap. Refusal removes cloud caps;
  local work may continue only when policy permits. There is no new blanket `--yes` flag.
- Cloud defaults currently have unknown prices/model aliases. The effective task limit is
  used as a conservative per-call reservation, not reported as an actual price estimate.
  Actual unknown cost remains unknown and retains its reservation, conservatively preventing
  further spending without headroom. Codex/Google admission limits are not native billing
  caps; the approval prompt says so. This may stop a cascade earlier than known actual costs.
- `status [id]` reads project state without backend/adapters or DB initialization. `merge id`
  and `discard id` act only on the selected persisted managed workspace, through B2 ownership,
  state, review, cleanliness and conflict guards. They do not push. Terminal telemetry is
  updated when its existing global DB is available; a telemetry failure after a successful
  workspace operation is reported explicitly.
- Results show task ID, state, provider, known/unknown cost, summary, stop reason and worktree.
  Successful write tasks show the explicit merge command. Complexity-5 fan-out retains exit
  code 3 naming M7. Failed runs exit 1; cancellation exits 130 and preserves evidence.

## Verification record

Combined coordinator verification on 2026-12-10:

- Ruff formatting/check passed (139 files); strict mypy passed (76 source files).
- Full offline pytest: **878 passed in 50.48 seconds**. Coverage includes the merged B1/B2/B3
  tests and CLI dry-run, consent refusal, privacy, zero caps, tier 0, unknown costs,
  verification preflight, merge/discard, M7 exit mapping and cancellation persistence.
- Offline wheel build and isolated installation passed. From outside the source repository,
  verified installed imports, registry/prices/migration assets, CLI help, schema v2, and a
  fake-adapter plan/run/verify/merge lifecycle in a temporary repository.
- `git diff --check` passed. No paid/live CLI/model calls, model downloads, image pulls,
  global installations or persistent service changes were used.

Independent exact-commit review is requested after this verified source is committed.
New CLI tests use scripted FakeAdapter instances, temporary git repositories and isolated
global SQLite paths. Local runtime tests use a fake HTTP transport, not a real model/CLI.

## Independent review corrections

Review of initial commit `8d8f8e7` reproduced seven actionable findings. That initial review
was blocked; its passing tests were not treated as review clearance. Corrections are:

| Finding | Correction and regression evidence |
|---|---|
| Failed local work can introduce secrets only in the task worktree | Subsequent privacy checks resolve changed paths against the actual owned workspace; the source-context text and sticky prior exclusions remain. A failed local secret-writing worker cannot trigger cloud escalation. |
| Fan-out planning caps can become paid execution after reclassification | The CLI records the already-planned M7 terminal stop without rerouting; runtime authorization rejects fan-out. A classifier scripted 5 then 3 cannot dispatch the forced $0.50 cloud route or ask for paid consent. |
| Directory references and oversized file prefixes omit secret content | Scan directory children within count/byte bounds; oversized files/directories fail cloud admission closed instead of accepting an incomplete scan. |
| Merge stages content changed after verification/review | Successful write verification persists a content fingerprint in TaskRecord. Final approval and merge compare it again; merge reloads state and checks before and after staging under its lock. Legacy passed records without a fingerprint require fresh verification. |
| Managed Git can execute configured programs | Central managed Git disables hooks/fsmonitor/submodule recursion/lazy fetching, neutralizes all discovered clean/smudge/process filters and diff programs, and rejects configured external merge drivers. Fingerprints and adapter change detection use that runner. No repository/global Git configuration is edited. |
| Availability probes overrun the task deadline | Wait for read-only probes only within the remaining task deadline, cache timed-out keys unavailable, and start no later probes after expiry. Native probes retain their existing fixed cleanup timeouts and may finish independently after the caller stops waiting. |
| Verification output fragments leak split credentials | Buffer bounded whole lines before redaction; omit oversized lines entirely and keep private-key redaction state across lines/fragments/EOF. Logs and failure tails both use sanitized output. |

Verification after these corrections: **892 offline tests passed in 59.92 seconds**;
Ruff formatting/check passed (144 files); strict mypy passed (77 source files).
`git diff --check` passed. One previous review test now expects an earlier verification
fingerprint failure, before any reviewer dispatch; no safety assertion was weakened.
The corrected source needs an independent exact-commit re-review; the initial blocked review
does not clear it. Wheel revalidation and re-review results are recorded in the final handoff.

Re-review of `866b070` independently passed 13 focused regressions but found three related
P1s, so that commit also remained blocked. The next corrections:

- Derive actual workspace paths from porcelain/untracked status and a no-renames diff against
  the task's original base commit, including worker-committed changes. Git inspection failure
  stops the task. Deleted changed files set a guard-only privacy-uncertainty flag rather than
  silently accepting an unscannable former file; it never enters classifier input.
- Fail directory scans closed on directory symlinks whose children were not traversed.
- Frame fingerprint records unambiguously with path length, mode, explicit kind and a fixed
  per-file SHA-256 digest. File bytes cannot impersonate another path's record. Changed
  directories/submodules that cannot be fully fingerprinted fail approval closed.

The additional regressions cover a failed committing worker with clean HEAD-relative status,
failed Git inspection, deleted changed files, an internal directory link hiding a secret,
and the deterministic two-files-to-one-file fingerprint collision. Unit fake workspaces now
carry their real base SHA; intentionally forged handles remain unverified. Final verification
and exact-commit re-review are pending for these additional corrections.

Re-review of `bb51cc5` independently passed 32 focused tests and confirmed those three
corrections, but remained blocked on one additional before/after-content case: replacing an
old secret with safe content still exposes the removed secret in Git's diff. The guard now
inspects original blobs for changed context paths as well as current files. Original content
is bounded to 512 paths, 1 MiB per blob and 4 MiB total; links/submodules, failed inspection
and exhausted limits fail cloud admission closed. This honors the explicit secret-scan
configuration and never sends baseline file contents to a classifier or provider. Regressions
cover overwritten secrets, oversized/missing originals, public originals, CRLF and the
explicit disabled-secret-scan control. The final exact-source checks/review are pending.

Re-review of `7e516d6` independently passed 39 focused tests and confirmed the original/current
version fix, but remained blocked on net-zero task-local history: a worker could commit a
secret and then remove it, leaving it visible to a normal history review. The guard now also
checks task-local commits, changed path globs and all newly reachable immutable objects,
including commit messages. It caps that inspection at 100 commits, 512 paths/objects, 1 MiB
per object and 4 MiB total; errors/limits deny cloud eligibility. It does not inspect arbitrary
pre-task repository history. Public task-history controls still permit fallback. The full
offline suite with this correction passed **908 tests in 65.18 seconds**, with Ruff (147
files) and strict mypy (79 source files) passing; final independent re-review is requested.

Re-review of `f93646f` independently passed 43 focused tests but found that reachability-only
enumeration misses reused baseline blobs/subtrees newly exposed by a task-local diff, and
that changed path strings also need secret-pattern checks. The history guard now collects
regular-file blob versions from both sides of every introduced commit's changed paths,
regardless of original reachability, and deduplicates/bounds them with the introduced objects.
Historical links/submodules fail inspection closed. Both current references and historical
path metadata receive secret-pattern checks; CLI diff stats are redacted too. Regressions
cover reused blobs/subtrees, token-bearing filenames and the public-history control. The
full suite before the final diff-stat regression passed **911 tests in 66.11 seconds**;
the final exact-tree suite/re-review are in progress.

## Pending acceptance and consent

The five-task live M3 sample-repository demo is **not run and not passed**. It needs a separate
approved batch identifying hardware, models/CLIs, tasks, verification commands, costs/caps
and cleanup. Phase B's actual Qwen4, CUDA/vLLM, llama.cpp, final-source adapter smoke, missing
real recordings and persistent-service lifecycle checks remain pending as registered in
[phase-b-acceptance.md](phase-b-acceptance.md). Qwen3.5 evidence does not satisfy Qwen4, and the
memory guard must not be bypassed. Paid/account-backed invocations, downloads, image pulls,
installations and persistent service changes require their specific consent.
