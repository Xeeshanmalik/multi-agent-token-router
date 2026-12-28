# CLI contracts (verified)

M6 implementation on 2026-12-28 rechecked Git2.56.1 `--version`, `clone -h` and `checkout -h`:
`clone --local --no-hardlinks --no-checkout -- <source> <owned-target>` and `checkout --detach
<full-local-commit>` are supported. The executor uses the existing no-hooks/no-filters Git
wrapper; it never fetches or initializes submodules. `agentstack eval --help` confirms existing
`--golden` and `--yes` flags. --yes approves the configured agent-call batch; distinct manifest
verification commands still require interactive approval before dispatch. Cached development
tools: Python3.12.16, Ruff0.17.6, mypy2.4.1. No real golden batch was run for this contract check.

M4 preparation on 2026-12-10 checked `rg 16.0.0` help/version (`--json`, `-F`, `-n`,
`-g`, `--max-count`, `--max-columns`, `--no-config`). The isolated project now locks
Tree-sitter 0.27.0 with JavaScript 0.25.0 and TypeScript/TSX 0.23.2 grammars. Installed
`Language(grammar)` / `Parser(language).parse(bytes)` APIs and valid sample trees were
verified directly; Python map extraction will use stdlib AST. These are preparation checks,
not map/selection implementation or live acceptance. See [`m4-plan.md`](m4-plan.md).

User scope decision 2026-12-11: M4 includes the minimal recorded token-comparison view in
existing `stats --since`; `--web` and general dashboards remain M5. Implementation is gated
on a later go. This preparation does not change command execution or add flags.

M3 integration rechecked `agentstack run --help`, `git --version` (2.56.1),
`git worktree -h` and `git status -h` on 2026-12-10 without paid calls. The existing
`run TASK [@agent] [--dry-run] [--readonly] [--max-usd N]` surface is retained, together
with `status [ID]`, `merge ID` and `discard ID`. Runtime/consent behavior is documented in
[`m3-integration.md`](m3-integration.md); no new external provider flags are introduced.

Captured on **2026-12-07** from `--help` / `--version` on the integration Mac. No paid calls,
logins or downloads were made. Re-run these checks whenever a CLI updates; adapters code against
this file, not against BUILD_PROMPT §2.

## Machine

| Item | Value |
|---|---|
| Chip | Apple M5 Max (arm64) |
| RAM | **36 GB** |
| OS | macOS 26.7.3 |
| Free disk | 1.6 TB |
| Port 8000 | free |
| Toolchain | uv 0.13.13 · Python 3.12.16 · ripgrep 16.0.0 · git 2.56.1 · gh, node, npm present |

## Installed vs missing

| Tool | Status | Version |
|---|---|---|
| `claude` | installed | 2.1.337 |
| `codex` | installed | codex-cli 0.174.0 |
| `agy` | installed (`~/.local/bin`) | 1.5.25 |
| `qwen` | installed | 0.29.5 |
| `ollama` | installed | 0.40.21 |
| `gemini` | **missing** | n/a |
| `llama-server`, `mlx_lm.server`, `mlx_vlm.server` | **missing** | n/a |
| `vllm`, `docker`, `nvidia-smi` | **missing** (expected on a Mac) | n/a |

## Differences from BUILD_PROMPT §2

| CLI | §2 says | Actually | Impact |
|---|---|---|---|
| claude | `--max-turns` if listed | **Not listed** | Don't pass it; bound runs with `--max-budget-usd` plus the adapter timeout. |
| claude | modes `plan\|acceptEdits\|auto\|dontAsk` | `acceptEdits\|auto\|bypassPermissions\|manual\|dontAsk\|plan` | Config accepts these; `bypassPermissions` requires `allow_dangerous: true`. |
| claude | `--bare` needs `ANTHROPIC_API_KEY` | `ANTHROPIC_API_KEY` **or** `apiKeyHelper` via `--settings`; also skips LSP, plugin sync, auto-memory, keychain reads | Detect either for untrusted repos. |
| codex | `codex exec --ask-for-approval …` | `-a/--ask-for-approval` is on **top-level `codex` only**; `codex exec` has `--approve-for-me` and `-c key=value` | M2: confirm `codex -a never exec …` or `codex exec -c approval_policy="never"` and pick one. |
| codex | `codex mcp-server` exposes `codex`/`codex-reply` | **No `mcp-server` subcommand**; there are `mcp` (manage servers) and `app-server` (experimental) | Nothing depends on it. Drop it from the docs. |
| codex | `-o out.json` | `-o` = `--output-last-message <FILE>` (final message only) | Use `--output-schema` + `-o` for the structured result, `--json` for usage events. |
| codex | `--profile` | `-p/--profile` layers `$CODEX_HOME/<name>.config.toml` on the base config | Fine. |
| agy | (none listed) | Extra: `--effort low\|medium\|high\|xhigh\|max`, `--print-timeout`, `-r/--resume` alias of `--conversation`; subcommands `models`, `usage` | Pass `--effort` explicitly; `agy usage` can feed the budget guard later. |
| qwen | `-p` expected | `-p/--prompt` exists but is **deprecated**; the positional prompt is one-shot by default | Use the positional prompt. |
| ollama | MLX runner via Ollama | `OLLAMA_HOST` confirmed; **`--help` doesn't mention MLX** | M1: check the runner and that the `qwen4:35b-a3b-nvfp4` tag exists (needs consent to pull). |

## Per-CLI contract

### claude 2.1.337
- Headless: `-p/--print`; `--output-format text|json|stream-json`; `--input-format`.
- `--json-schema <schema>` (print only); `--max-budget-usd <amount>` (print only).
- `--permission-mode acceptEdits|auto|bypassPermissions|manual|dontAsk|plan`.
- `--permission-prompts host|none` (default `host`); `none` denies anything that would prompt.
- `--allowedTools/--allowed-tools <tools...>`, `--append-system-prompt`, `--mcp-config <configs...>`,
  `--strict-mcp-config`, `--settings <file-or-json>`, `--add-dir`, `--model`, `--fallback-model`.
- `-r/--resume [id]`, `--no-session-persistence` (print only).
- `--bare`: skips hooks, LSP, plugin sync, auto-memory, keychain reads and CLAUDE.md discovery;
  auth only via `ANTHROPIC_API_KEY` or `apiKeyHelper`.
- `--dangerously-skip-permissions` exists; never used unless config opts in.

### codex-cli 0.174.0
- `codex exec [OPTIONS] [PROMPT]`; subcommands `resume`, `fork`, `review`.
- `--json` (JSONL events), `-o/--output-last-message <FILE>`, `--output-schema <FILE>`.
- `-s/--sandbox read-only|workspace-write|danger-full-access`, `-m/--model`, `-p/--profile`,
  `-C/--cd <DIR>`, `-c/--config key=value`, `--skip-git-repo-check`, `--approve-for-me`.
- `--oss` + `--local-provider lmstudio|ollama` (tier 1 fallback).
- `--ignore-user-config`, `--ignore-rules`; dangerous: `--dangerously-bypass-approvals-and-sandbox`,
  `--dangerously-bypass-hook-trust` (never used).
- `codex exec resume [SESSION_ID] [PROMPT]` or `--last`; also accepts `--json`.
- Top-level `codex -a/--ask-for-approval on-request|never`.

### agy 1.5.25
- `-p/--print/--prompt`, `--output-format text|json|stream-json`, `--input-format text|stream-json`.
- `--json-schema` (inline JSON or a file path), `--mode accept-edits|auto|plan`, `--sandbox`,
  `--model`, `--effort low|medium|high|xhigh|max`, `--print-timeout`.
- `--continue/-c`, `--conversation/-r/--resume <id>`, `--add-dir`, `--settings`.
- Subcommands: `models`, `usage`, `conversations`, `mcp`, `acp`.

### qwen 0.29.5
- Positional `query` = one-shot; `-i/--prompt-interactive` for interactive.
- `-o/--output-format text|json|stream-json`; `--json-schema` (JSON literal or `@file`; registers a
  synthetic `structured_output` tool and ends the session on the first valid call).
- `--approval-mode plan|default|auto-edit|auto|yolo`; `-y/--yolo` (never used).
- `-m/--model`, `--auth-type openai`, `--openai-base-url`, `--openai-api-key`; env `OPENAI_*` per §2.
- `--max-tool-calls N` (exit code 55 when exceeded); `-s/--sandbox`.
- Verdict: usable headless, so the tier 1 fallbacks (`codex --oss`, built-in worker) are backups only.

### ollama 0.40.21
- `ollama serve`; `OLLAMA_HOST` (default `127.0.0.1:11434`), set to `127.0.0.1:8000` for agentstack.

## Not confirmable without consent (paid call, login check or download)

- JSON output field names: claude `result`/`session_id`/`total_cost_usd`/`structured_output`;
  codex JSONL event names; agy `.response`; qwen JSON shape. **M2 fixtures.**
- Login state of claude, codex, agy. **M1/M2 `doctor`.**
- agy: unknown `--model` exits non-zero; AGENTS.md/GEMINI.md discovery.
- codex: MCP auto-cancel in `exec`; project config only for trusted projects.
- claude `-p` running repo hooks and `.mcp.json` in untrusted folders.
- Qwen4-35B-A3B: tag/availability, memory footprint, `reasoning_effort` mapping per backend. **M1.**
- Gemini CLI path (not installed) and the whole CUDA path (no Nvidia here): manual or Linux test.

## Risks noted for M1

- **36 GB RAM** puts this Mac in the "Mac 32 GB → Qwen4 4-bit, 32k, benchmark first" profile,
  not ≥48 GB. A 4-bit 35B MoE plus the ~20.5B N-gram table may not leave the memory guard's
  4 GB headroom; M1 must measure before choosing between it and a smaller Qwen.

## Integration update (2026-12-09)

- Toolchain rechecked: git 2.56.1, uv 0.13.13, ruff 0.17.6, mypy 2.4.1, pytest 9.2.0.
  `uv build --help` confirms `--wheel`, `--out-dir`, and `--offline`.
- `codex exec resume --help` confirms `--output-schema`, `--json`, `-o`, `-m`, and `-c`;
  no `-s` sandbox option. The adapter uses `-c sandbox_mode=...` on resume.
- Earlier "not confirmable" notes are historical. Recorded Claude success/budget failure,
  Codex success, and agy success fixtures now exist. Codex error, Qwen real output, Gemini,
  and CUDA remain unverified. No live calls or model downloads were made in this integration.
- `doctor --smoke [--yes]` is now implemented. It checks each installed CLI in a scratch git
  repository, uses read-only mappings, asks consent per call, and preserves raw artifacts in
  `.agentstack/runs/`. Missing CLIs or a stopped local model are reported as skipped. Declined
  or failed checks exit 1. `--yes` authorizes live calls; it is not used by offline tests.
- Global-only `trusted_repos` holds exact canonical repository paths, default empty. The
  scratch repository is untrusted, so Claude uses its existing `--bare` behavior.
- Shared `next_run_dir` now returns absolute paths, rejects task-path escapes, and allocates
  attempts atomically. B2 can rely on it for paths passed to child processes. Run artifacts
  under `.agentstack/` are excluded from git-derived `files_changed`.
- Pytest now exposes `tests/fixtures` on its import path; agents may import
  `fake_openai_server` directly. CI installs ripgrep so the search test runs on both platforms.

## Final-review corrections (2026-12-09)

- Docker is still unavailable on this Mac. `--env` and `--pull=never` were checked against
  the [official Docker run reference](https://docs.docker.com/reference/cli/docker/container/run/),
  not a live container. The latter prevents an implicit image pull after the consent check.
- vLLM cache reuse requires the snapshot named by `refs/main`, a config, and either the
  monolithic weights or every shard named by its index. Partial and unselected snapshots
  still require consent. Without explicit automatic-model-download consent, the container
  receives `HF_HUB_OFFLINE=1`; see the
  [Hugging Face environment reference](https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables#hfhuboffline).
  It fails locally if another artifact is missing instead of silently downloading it.
- Daemons require automatic model weights to be cached via `agentstack up` before installation;
  they are not installed with persistent permission to fetch future model revisions.
- LocalClient checks raw HTTP chunks before decompression or SSE line buffering, including
  partial lines and error bodies. An interruptible reader also enforces the caller's deadline
  while raw I/O blocks. HTTPX 0.29.0's documented
  [trace extension](https://www.python-httpx.org/advanced/extensions/#trace) exposes each new
  connection's stream/socket; cancellation shuts down that owned socket, and the FIFO permit
  is released by the reader after cleanup. `Connection: close` prevents cross-call socket reuse.
  User streaming callbacks remain on the caller's thread. Custom transports which ignore
  cancellation keep their permit until their read exits, without blocking the caller.
  Bounded tools clean up their process group on interruption,
  and preserve truncation/continuation notices within the output cap.
- Malformed CLI usage, session and cost metadata remain unknown. Plain stdout auth/rate-limit
  failures are classified before result assembly; malformed metadata cannot mask the failure.

## Integration pricing

M5 protocol/config checks (2026-12-12): installed Claude Code 2.1.346 reports `claude mcp`
management commands via `--help`. No server/task was started and no user configuration was
changed. Project MCP config uses the actual `mcpServers.director` stdio envelope, preserving
other servers, per the [Claude Code MCP reference](https://code.claude.com/docs/en/mcp).
The stdio implementation follows the official
[transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports),
[lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle),
[tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) and
[elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)
contracts. Runtime approval is separate from untrusted tool arguments; clients without
negotiated form support cannot implicitly authorize paid calls or verification commands.
M5's existing init/open/shell/install-launchers/mcp commands are now implemented. Existing
stats --since/--web flags are retained; dashboard binds only 127.0.0.1:8765. Installed
osascript rejects --help but prints its usage; this read-only probe did not send AppleEvents.
Generated launcher scripts require later user-approved Finder/Raycast setup; none was run.

M4 implementation checks (2026-12-11): `agentstack stats --help` retains `--since` and
`--web/--no-web`, with no experiment-execution flags. Plain `stats --since 7d|24h` reads
metadata-only comparison observations without creating/migrating a database or constructing
runtime/model services. `--web` still exits 3 naming M5. Empty/fake-only stores explicitly
report no live comparison; unknown/incomparable pairs have no aggregate savings claim.
Git 2.56.1's `--literal-pathspecs` and `add -h` were verified; managed merge stages only
explicit changed source paths, excluding `.agentstack` even when it is not ignored.
No force-add, sandbox relaxation or global configuration change is used.

`data/prices.yaml` contains exact model IDs with USD rates per million tokens, checked
2026-12-09 against primary sources:

- [Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing): Opus 5.5 and
  Sonnet 5.5 input, output, and cache-hit rates.
- [OpenAI pricing](https://developers.openai.com/api/docs/pricing): GPT-6.2 Astra and Sol
  Standard short-context input, output, and cached-input rates.
- [GPT-5-Codex model reference](https://developers.openai.com/api/docs/models/gpt-5-codex):
  historical rates for replaying usage records; the reference marks this model shut down.
- [Gemini pricing](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite): Gemini 3.5
  Flash-Lite Standard input, output, and cached-input rates.

These are API list-price estimates, not subscription charges or budget guarantees. CLI-reported
USD takes precedence. Unspecified models and aliases stay `None`; agy aliases are not silently
mapped to Gemini API models. Cache-write premiums, tool/storage charges, regional uplifts,
service-tier changes and long-context uplifts are not represented by this simple table.
