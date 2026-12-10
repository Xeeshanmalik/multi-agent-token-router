# agentstack

A local-first CLI that turns any git repository into a multi-agent development workspace. A
Director routes each request to the cheapest agent that can pass the project's own verification
(local Qwen → Codex → Claude Code, with the Google agent for long-context and audit work).

**Status: M3 Director integration implemented; live acceptance pending.** `run`, `--dry-run`,
`status`, `merge` and `discard` compose the routing, budget, workspace, verification and review
services. Runtime usage and verification are tracked in [`docs/m3-integration.md`](docs/m3-integration.md).
Phase B review evidence is in [`docs/phase-b-integration.md`](docs/phase-b-integration.md);
its [live acceptance register](docs/phase-b-acceptance.md) remains pending.
Later milestone commands remain stubs. The full spec is in
[`docs/BUILD_PROMPT.md`](docs/BUILD_PROMPT.md), and the verified CLI flags are in
[`docs/cli-contracts.md`](docs/cli-contracts.md).

## Development

```sh
uv sync
uv run agentstack --help
uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run pytest -q
```

`agentstack doctor --smoke` runs tiny read-only tasks in an empty scratch repository and saves
artifacts under `.agentstack/runs/`. It asks before each live task; `--yes` consents to those
calls. It never starts a model server or downloads weights. Cloud CLI account/model settings
determine cost; Claude receives a USD cap, while other CLIs have no native USD cap.

Claude uses `--bare` for repositories outside the global trust list. Add exact, absolute paths
only in `~/.agentstack/config.yaml`:

```yaml
trusted_repos:
  - /absolute/path/to/repository
```

Project configuration cannot set this list. Paths are canonicalized; trusting a directory does
not automatically trust repositories below it. `--bare` requires an API key or configured
credential helper, so an untrusted-repository smoke check may report an authentication failure.
