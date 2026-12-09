# Phase B integration

Base: `dcf19ed` (`origin/main`, fetched 2026-12-09). B1/B2 implementations and B3's
LocalClient follow-up are merged upstream. Integration branch: `integration/phase-b-fixes`.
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

## Agent work still required

| Agent | Fixes assigned | Integration dependency |
|---|---|---|
| B1 | Exact/complete model-cache checks; one LocalClient deadline across queue, retries and streaming; early cancellation | B3 consumes the deadline API |
| B2 | Redact Codex last-message artifacts; robust stdout/malformed-output diagnostics and availability checks; regression for task cwd differing from coordinator cwd | Absolute run paths are supplied by the shared allocator |
| B3 | Enforce task deadline through model and tools; bounded reads/processes; normalize tool failures; close Qwen health clients; fake read-only behavior | Rebase after B1's API commit |

Agents should now branch from `integration/phase-b-fixes` so their fixes include the shared
changes; their original implementation commits are already merged upstream. B3 may continue
its existing branch and merge this integration branch. Shared helper, config, CLI, packaging,
CI, pricing and documentation edits belong to the integrator.

B1's agreed client extension is `deadline: float | None = None` on `chat` and `chat_json`,
an absolute `time.monotonic()` deadline covering queueing, retries/backoff and streaming.
Existing callers remain valid. B3 passes the same `started + task.timeout_s` deadline for
every turn and also bounds tool execution by the remaining time. These are client methods,
so no shared contract changes are needed.

## Verification of shared changes

- Ruff formatting and lint: passed. Strict mypy: passed for all 34 source files.
- Offline pytest: **285 passed**. The workspace sandbox initially denied loopback binds for
  16 fake-server tests; the approved rerun passed. Application sandbox settings were unchanged.
- Built and installed the wheel offline into an isolated target directory. From outside the
  repository, verified packaged registry/profiles, packaged token prices, cost estimation,
  unknown-model behavior and CLI imports.
- No B1/B2/B3 follow-up commits were present at verification time. This verifies the shared
  changes against the merged baseline; milestone acceptance is still open below.

## Acceptance gaps

- Qwen4 serving/schema acceptance on the 36 GB Mac remains unverified. The earlier live
  demonstration used Qwen3.5-9B; the memory guard refused the larger profile.
- CUDA and llama-server flags require a supported machine/binary; do not install or pull them
  without consent.
- Real Codex error, Qwen output and Gemini fixtures are missing. Existing agy error fixtures
  are synthetic. Live smoke checks require explicit consent and have not been run here.
- Full milestone acceptance waits for the assigned fixes, review, and required verification.
  No paid calls, image pulls, model downloads, daemon installation or global installs are
  authorized by the integration go-ahead alone.
