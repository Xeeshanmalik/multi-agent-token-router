# Phase B integration

**Closeout status (2026-12-09): code integrated, offline verified, review cleared;
live acceptance pending.** This does not mark the M1/M2 live acceptance criteria passed.

Reviewed source: `d6d0043b07e58f10d503f289448a302da92e45f3`. The final reviewer reported
**no remaining actionable findings** at that exact commit. The reviewer independently
reproduced the 100 ms deadline case (~102.2 ms), FIFO ownership through blocked-reader
cleanup, caller-thread streaming callbacks, and lossless paging of all five 1995-character
lines. The reviewer did not rerun the coordinator's full test suite or wheel checks.

Coordinator evidence for that source: 405 offline tests passed in 31.00 seconds; Ruff
format/check passed; strict mypy passed for 36 source files; an offline built/installed wheel
passed packaged-data, CLI-import, estimates and download-safe-default checks. No paid calls,
live models, downloads, daemon installation or global installation were used for those checks.
The closeout merged as `ee60146c340f5b7b1eb5c1a8d7ba7c4d2f84b9d0` through
[PR #13](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/13). Both final CI jobs
passed at closeout head `567144f752cf008808671eabb2f808797eb0b0d3`:
[Ubuntu](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/48296076347/job/148275698800)
completed 2026-12-09 11:55:05 UTC;
[macOS](https://github.com/Xeeshanmalik/multi-agent-token-router/actions/runs/48296076347/job/148275699301)
completed 2026-12-09 11:55:49 UTC. These jobs include lint, typing, offline tests and
installed-wheel checks. M3 seed validation is recorded separately and does not replace
Phase B evidence. All remaining checks and required consent are in
[`phase-b-acceptance.md`](phase-b-acceptance.md).

Base: `71e96c9` (`origin/main`, fetched 2026-12-09), which includes PR #12 and the
B1/B3 fixes from PRs #10 and #11. Final integration branch:
`integration/phase-b-final-review`. B2's remaining commit `63d6e28` is applied as `9165287`.
The coordinator's original checkout and untracked `tasks/` are preserved.

## Shared work

- Global-only, exact-path repository trust feeds Claude's existing `trusted` argument.
- Installed packages locate token prices beside the packaged registry; verified rates retain
  unknown models as unknown. Google uses the shared estimator for explicit known model IDs.
- Run allocation returns absolute paths, rejects task-path escapes, and handles concurrent
  attempts. Default adapter artifacts live under `.agentstack/runs/`, excluded from changed files.
- Consent-gated `doctor --smoke` checks adapters read-only in a scratch repository. Offline
  tests use fake adapters only. The command never starts servers or downloads models.
- Fixture imports and CI ripgrep availability are standardized. Shared contracts and telemetry
  DDL remain unchanged; budget exhaustion retains the existing `crash` mapping.

## Combined agent fixes

| Agent | Fixes included | Source |
|---|---|---|
| B1 | Model-cache consent checks; LocalClient deadline across queue, retries and streaming; early cancellation | PR #10, combined with the deadline implementation in PR #11 |
| B2 | Codex final-message redaction including interrupted runs; failure diagnostics and safe availability checks; differing-cwd regression | `63d6e28`, applied as `9165287` |
| B3 | Task deadlines through model and tools; bounded reads/processes; normalized tool failures; Qwen health-client cleanup; fake read-only behavior | PR #11, including truncation-race fix `842eb69` |

The remaining B2 changes were applied to current `main`; B3's code and tests were confirmed
identical to its final branch before integration, so those commits were not replayed. Shared
helper, config, CLI, packaging, CI, pricing and documentation edits remain integrator-owned.

B1's agreed client extension is `deadline: float | None = None` on `chat` and `chat_json`,
an absolute `time.monotonic()` deadline covering queueing, retries/backoff and streaming.
Existing callers remain valid. B3 passes the same `started + task.timeout_s` deadline for
every turn and also bounds tool execution by the remaining time. These are client methods,
so no shared contract changes are needed.

## Final-review fixes

The review of `d735da0` identified six blockers; all are addressed in this worktree:

| Finding | Correction | Regression coverage |
|---|---|---|
| Partial vLLM cache bypasses consent | Validate selected `refs/main` snapshot and every indexed shard; default to offline Hub access and disallow implicit Docker pulls; daemons require cached model weights | Partial/complete sharded snapshots, stale snapshots, explicit consent, offline defaults and daemon refusal |
| Partial SSE lines hide timeouts/cancellation | Interruptible HTTP reader bounds the caller while raw reads block; abort the owned socket; also guard raw chunks before decoding | Trickling and blocked streams, silent-socket cancellation, FIFO ownership and callback thread affinity |
| Tool subprocess survives interruption | Kill/reap its process group on exceptions, including Ctrl-C, while preserving the original exception | Interrupted polling invokes cleanup for KeyboardInterrupt and RuntimeError |
| Malformed CLI metadata escapes result assembly | Validate usage, item, session and cost metadata; retain unknown totals when any Codex turn is malformed | Malformed containers/counts/session/cost fields and mixed valid/invalid turns |
| Stdout-only errors lose their classification | Include stdout/final-message diagnostics when classifying failures | Plain stdout 401 and 429 failures for both Claude and Codex |
| Tool-output slice removes truncation footers | Reserve footer space before adding whole lines | Notices reach the next turn; continuation reproduces every displayed line without gaps |

The re-review of `1e63a10` confirmed the original six reproducers passed and found two related
issues: a blocked raw read could delay the caller, and footer insertion could clip a line
while suggesting the next line. Both are now corrected. The reader retains its FIFO permit
until I/O cleanup completes, even for a custom transport which ignores cancellation. Real
connections use HTTPX's trace extension to wake their socket; `Connection: close` ensures
aborting one call cannot close a connection reused by another. User callbacks stay on the
caller thread. The reviewer-style 100 ms deadline reproducer returned in 100.8 ms locally.

The final re-review cleared `d6d0043` with no remaining actionable findings. No source or
test assertions were weakened to obtain a pass; new tests use mocks or the fake OpenAI server.

## Verification of the combined code and review fixes

- Initial combined source commit: `9165287` (376 tests passed before the final review).
- Ruff formatting and lint: passed. Strict mypy: passed for all 36 source files.
- Full offline pytest with all review fixes: **405 passed in 31.00 seconds**.
  This includes B3's final-output-size truncation regressions, B2's artifact-redaction and
  differing-cwd tests, and the new review regressions above. The fake OpenAI server
  used the approved loopback test permission; application sandbox settings were unchanged.
- Built and installed the combined wheel offline into an isolated target directory. From
  outside the repository, verified packaged registry/profiles, prices, known/unknown model
  estimates, CLI imports, the raw stream guard and download-safe vLLM defaults.
- `git diff --check` passed. Shared contracts and telemetry DDL are unchanged from the
  initial Phase B integration base `dcf19ed`.
- Final review scope is `dcf19ed..HEAD`, including interactions between the shared changes,
  B1/B3 and B2; `origin/main..HEAD` isolates the newly applied B2 changes and this handoff.

## Acceptance gaps

- Qwen4 serving/schema acceptance on the 36 GB Mac remains unverified. The earlier live
  demonstration used Qwen3.5-9B; the memory guard refused the larger profile.
- CUDA and llama-server flags require a supported machine/binary; do not install or pull them
  without consent.
- Real Codex error, Qwen output and Gemini fixtures are missing. Existing agy error fixtures
  are synthetic. Live smoke checks require explicit consent and have not been run here.
- Final code review and offline integration verification are complete. The live acceptance
  checks above remain outstanding; passing tests does not establish full milestone acceptance.
  No paid calls, image pulls, model downloads, daemon installation or global installs are
  authorized by the integration go-ahead alone.
