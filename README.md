# agentstack

A local-first CLI that turns any git repository into a multi-agent development workspace. A
Director routes each request to the cheapest agent that can pass the project's own verification
(local Qwen → Codex → Claude Code, with the Google agent for long-context and audit work).

**Status: M0 (skeleton).** Commands exist as stubs. The full spec is in
[`docs/BUILD_PROMPT.md`](docs/BUILD_PROMPT.md), and the verified CLI flags are in
[`docs/cli-contracts.md`](docs/cli-contracts.md).

## Development

```sh
uv sync
uv run agentstack --help
uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run pytest -q
```
