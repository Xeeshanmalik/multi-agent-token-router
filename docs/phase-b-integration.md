# Phase B integration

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

## Verification of the combined code

- Verified source commit: `9165287` (B2 plus the merged B1/B3 fixes).
- Ruff formatting and lint: passed. Strict mypy: passed for all 34 source files.
- Full offline pytest: **376 passed in 31.91 seconds**, including B3's final-output-size
  truncation regressions and B2's artifact-redaction/differing-cwd tests. The fake OpenAI server
  used the approved loopback test permission; application sandbox settings were unchanged.
- Built and installed the combined wheel offline into an isolated target directory. From
  outside the repository, verified packaged registry/profiles, prices, known/unknown model
  estimates, CLI imports and missing-binary availability checks.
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
- Final review and the live acceptance checks above remain outstanding. Offline integration
  verification is complete; passing tests alone do not establish full milestone acceptance.
  No paid calls, image pulls, model downloads, daemon installation or global installs are
  authorized by the integration go-ahead alone.
