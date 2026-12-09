# M3 preparation handoff

Recorded 2026-12-09. **Preparation verified; M3 implementation and live acceptance pending.**

Phase B merged through [PR #13](https://github.com/Xeeshanmalik/multi-agent-token-router/pull/13)
as `ee60146c340f5b7b1eb5c1a8d7ba7c4d2f84b9d0`. The exact reviewed source was
`d6d0043b07e58f10d503f289448a302da92e45f3`; its final review had no remaining actionable
findings. The 405-test source verification and both successful CI receipts are recorded in
[phase-b-integration.md](phase-b-integration.md). The reviewer did not rerun the full suite.

## Published seed

Branch `integration/m3-contracts` contains the shared public records/protocols, exclusive
ownership rules, v2 telemetry schema and additive transactional migration. Existing adapters
preserve worker completion status; smoke checks reject partial results. Contract declarations
remain available only through the public `agentstack.contracts` import surface. No routing,
budget, workspace, verification or orchestration service implementation is claimed here.

Read [m3-interfaces.md](m3-interfaces.md) for exact constructors, method signatures and
semantics. Complete implementation prompts live in [B1](../tasks/M3-B1.md),
[B2](../tasks/M3-B2.md) and [B3](../tasks/M3-B3.md). Machine-readable ownership is in
`tasks/m3-ownership.json`; all unspecified/shared files remain coordinator-owned.

B1 and B2 can implement independently. B3 can build protocol-based unit tests immediately,
then uses the coordinator's combined B1/B2 base for real-component fake integration tests.
The coordinator retains contracts, schema/migrations, config, CLI/runtime wiring, shared
fixtures, packaging/CI, cross-component integration and final review.

## Seed verification

- Full offline pytest: **479 passed in 30.84 seconds**.
- Ruff format/check passed (81 files); strict mypy passed (40 source files).
- Offline wheel build and isolated installation passed. Importing that installed wheel
  from outside the repository verified public protocol type resolution, zero-dollar caps,
  packaged migration data and v1-to-v2 migration. Unit tests additionally verify legacy
  unknown cost remains unknown, data preservation, rollback, idempotency and schema parity.
- Tests cover parsed completion status across adapters, partial smoke rejection, strict
  budget/record validation and representative exclusive ownership rules.
- `git diff --check` passed. Tests used mocks/fake HTTP, isolated SQLite and temporary files;
  no paid calls, model downloads, image pulls, global installs or daemon changes were used.

These results verify the preparation seed, not services the agents have yet to implement.
No implementation agent was started by this handoff. Each prepared worktree must start at
the exact published seed SHA reported in the coordinator's handoff.

## Outstanding acceptance and consent

Every entry in [phase-b-acceptance.md](phase-b-acceptance.md) remains pending: actual Qwen4
serving, CUDA/vLLM, llama.cpp, final-source cloud/local adapter smoke, missing real fixtures,
and persistent service lifecycle checks. Qwen3.5 evidence does not satisfy Qwen4 acceptance;
the memory guard must not be bypassed. The M3 five-task live demonstration is also pending.

Those live batches need explicit authorization. Paid/account-backed calls require the chosen
model and estimate/cap; downloads, image pulls, installations and persistent service changes
need their specific consent. Cached local inference has no provider token fee, but this
preparation go did not authorize live server activation or a live test batch. Failed, skipped,
hardware-blocked or unperformed checks must not be recorded as passed.
