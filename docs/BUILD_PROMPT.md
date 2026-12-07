# Build prompt: `agentstack` — a token-optimizing multi-agent director (v2)

> Save this file as `docs/BUILD_PROMPT.md` in an empty git repo, then tell Claude Code or Codex: "Read docs/BUILD_PROMPT.md and do M0."
> Facts were checked on 2026-12-06. Agent CLIs change often: **verify every flag with `--help` before coding against it.**

---

## 1. Role, goal and the one rule

You are a staff-level Python engineer building **`agentstack`**: a local-first CLI that turns any git repository into a multi-agent development workspace with one command, on an **Apple M5 MacBook (MLX)** or a **Linux machine with Nvidia GPUs (CUDA)**, switched by one flag: `--gpu mlx|cuda|auto|none`.

A **Director** receives every request, picks the agent, runs it headlessly in an isolated worktree, verifies the result with the project's own tests, and escalates only when verification fails.

> **The one rule: use the cheapest agent that can pass verification.** Frontier tokens go to planning, hard reasoning and final review, never to boilerplate. Quality is the constraint; cost is what gets minimized.

Corollaries:
- **One agent per task by default.** Multi-agent collaboration happens only where it has measurable value: fan-out of large epics, and an independent review of high-risk changes.
- **Reuse the native harnesses.** Claude Code, Codex, Antigravity and Qwen Code already do coding well. `agentstack` orchestrates them; it does not re-implement a coding agent.
- **The Director never edits project files and has no free shell.** Only deterministic orchestrator code touches git, worktrees and the verify command.

### Agents and starting priors

These are initial priors. The adaptive router may override them with measured performance.

| Tier | Agent | Invocation | Prior strengths |
|---|---|---|---|
| 0 | Director's local model | OpenAI-compatible HTTP | Trivial answers: explain, regex, shell one-liners, commit messages |
| 1 | Local worker on Qwen4 | `qwen` CLI (Qwen Code) → `127.0.0.1:8000/v1`; fallbacks below | One-file edits, docstrings, single-function tests, small bugs with a trace, log summaries, **all privacy-restricted work** |
| 2 | Codex CLI | `codex exec` | Well-specified features over 2–5 files, algorithms, test suites, isolated patches, read-only second-opinion review |
| 2 | Google agent: Antigravity CLI `agy` (or Gemini CLI with a paid key) | `agy -p` / `gemini -p` | Whole-repo audits, call-chain and dependency tracing, long logs/docs, multimodal (screenshot → UI), research. **Read-only by default** |
| 3 | Claude Code | `claude -p` | Cross-module refactors, architecture, ambiguous or concurrency bugs, security-sensitive code, epic planning, final review and integration |

Default escalation ladder: `local → codex → claude`. The Google agent is chosen by rule or score (long context, multimodal, audit), and it is the lateral fallback for Codex and vice versa.

---

## 2. Verified facts to design around (2026-12-06)

These are starting points. In M0, confirm each with `<cli> --help` / `--version` and record the results in `docs/cli-contracts.md`.

**Claude Code (`claude`)**
- `claude -p "<task>" --output-format json` → `result`, `session_id`, `total_cost_usd` (client-side estimate), usage. `--json-schema '<schema>'` → `structured_output` (may be absent; check).
- `--permission-mode plan|acceptEdits|auto|dontAsk`, `--allowedTools "…"`, `--max-budget-usd N`, `--resume <id>`, `--append-system-prompt`, `--mcp-config`. `--max-turns` if `--help` lists it.
- `--permission-prompts none` (v2.1.259+) denies anything that would prompt in unattended runs.
- `--bare` skips repo hooks, MCP servers and CLAUDE.md, and needs `ANTHROPIC_API_KEY` (no subscription login). Without `--bare`, `-p` runs a repo's `.claude/settings.json` hooks and `.mcp.json` servers even in untrusted folders. So use `--bare` only for untrusted repos, not by default.

**Codex CLI (`codex`)**
- `codex exec "<task>"`; `--json` streams JSONL events (`thread.started`, `turn.started`, `turn.completed`, `turn.failed`, `item.*`, `error`).
- `--sandbox read-only|workspace-write|danger-full-access`, `--ask-for-approval on-request|never`, `-m`, `--output-schema file.json`, `-o out.json`, `codex exec resume`, `--profile`.
- `--oss --local-provider ollama|lmstudio` runs Codex on a local model (a tier 1 fallback).
- `codex mcp-server` exposes `codex` and `codex-reply`. MCP tool calls inside headless `codex exec` may be auto-cancelled, so don't depend on them.
- Project config and project MCP servers load only for trusted projects.

**Google agent**
- Gemini CLI stopped serving individual Google accounts (free/Pro/Ultra) on 2026-06-18; it still works with **paid Gemini/Enterprise API keys**. The replacement is **Antigravity CLI (`agy`)**.
- `agy -p "<task>" --output-format json|stream-json` (answer in `.response`), `--json-schema`, `--mode accept-edits|plan|auto`, `--sandbox`, `--model <slug>` (unknown slug exits non-zero), `--continue`, `--conversation <id>`. Headless uses cached credentials, so sign in interactively once.
- Reads `AGENTS.md`; still honors `GEMINI.md`. Config: `google_agent: agy | gemini`.

**Local model: Qwen4-35B-A3B** (released 2026-12-04, Apache-2.0)
- MoE: ~35B parameters, ~3.8B active per token, plus a ~20.5B N-gram embedding table; 1M context; text/image/video. Day-0 support in MLX, vLLM, SGLang, llama.cpp, Transformers.
- `reasoning_effort`: `xhigh|high|low|off`, **default `high` (token-hungry)**. Always set it per call. In M1, probe how each backend accepts it (top-level field vs `chat_template_kwargs`) and lock the mapping in with a test.
- **Mac (`--gpu mlx`), default engine:** Ollama MLX runner, `qwen4:35b-a3b-nvfp4` (4-bit), `OLLAMA_HOST=127.0.0.1:8000` → `http://127.0.0.1:8000/v1`. Alternatives: llama.cpp `llama-server` with a GGUF Q4_K_M (MTP draft gave ~22% speedup on M5), or `mlx_vlm.server --draft-kind mtp`. `mlx_lm.server` cannot use MTP drafters.
- **Nvidia (`--gpu cuda`), default engine:** `vllm/vllm-openai:qwen4` serving `Qwen/Qwen4-35B-A3B-FP8` (39.7 GB weights; the N-gram table lives in pinned host RAM) with
  `--trust-remote-code --enable-prefix-caching --max-model-len auto --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 --speculative-config '{"method":"mtp","num_speculative_tokens":3,"index_share_for_mtp_iteration":true}'`.
  Without `--tool-call-parser`, tool calls return as unparsed text. 24–32 GB cards → llama.cpp GGUF Q4_K_M. Ampere isn't on vLLM's day-0 list, so try llama.cpp first.
- Small Macs (16–24 GB): a smaller Qwen (e.g. Qwen3.5-9B MLX), and the router lowers its tier 1 expectations.
- Realistic latency: a classifier call is roughly 0.5–1.5 s on an M5 (prefill + ~80 output tokens), not 200 ms. Design for that.

**Qwen Code (`qwen`, npm `@qwen-code/qwen-code`)**: `OPENAI_BASE_URL`, `OPENAI_API_KEY` (any non-empty string locally), `OPENAI_MODEL`. Confirm its headless flag (`-p` expected, as a Gemini CLI fork) and JSON output with `qwen --help`.
- Tier 1 fallback order if Qwen Code is unsuitable headless: (a) `codex exec --oss --local-provider ollama` (Mac only); (b) a minimal built-in local worker: a direct API call with three tools (`read_file`, `search` via ripgrep, `apply_patch`), confined to the worktree.

---

## 3. Design principles (non-negotiable)

1. **Hybrid router, never an unconstrained LLM.** Deterministic policy → local classifier → adaptive meta-router. No LLM output can override privacy, permission or budget policy.
2. **Verification-driven, bounded cascade.** Start at the cheapest eligible tier; after any write, run the verify command; on failure escalate one tier (max 2). A provider error or rate limit causes a *lateral* fallback within the same tier and does not count as an escalation.
3. **Pass by reference, never by transcript.** Agents share small on-disk artifacts (briefs, repo map, `state.json`) with paths and line ranges, never pasted histories or whole files.
4. **Isolation.** Every write task runs in its own git worktree. Nothing reaches the user's checkout until `agentstack merge <id>`. Never push.
5. **Read-only by default for analysis.** Audits, reviews and research run in plan/read-only modes and write their findings to the brief.
6. **Local-first privacy.** `privacy.local_only` paths and prompts with detected secrets never reach a cloud agent, and there is no cloud fallback for them.
7. **Consent before cost.** Never download model weights, pull Docker images, install packages or make paid agent calls without explicit confirmation (an interactive prompt or `--yes`), showing size or estimated cost.
8. **Measured, explainable, auditable.** Every decision records its reasons; every attempt records tokens, USD, latency and verify outcome. Savings are reported from data, never asserted.
9. **Thin, replaceable parts.** One adapter per CLI and one backend per engine, behind typed interfaces. Model and profile tables are data files, not code.
10. **Boring tech for v1.** Python 3.12, `uv`, `typer` + `rich`, `pydantic` v2, `httpx`, stdlib `sqlite3` (WAL mode), the official `mcp` SDK (FastMCP), `ripgrep`, `tree-sitter` (Python `ast` fallback), `pytest`, `ruff`, `mypy`. **No LangGraph, LangChain, Google ADK, FastAPI, Redis or frontend framework in v1**; the Director is a few hundred lines of plain, debuggable code (see §9 for the later roadmap).

---

## 4. Architecture

```
Finder Quick Action / Raycast / terminal
        │  agentstack open <repo>   (init if needed → up → Director shell)
        ▼
user ─┬─ agentstack shell / run "<task>"           (headless or REPL)
      └─ claude (interactive) ── MCP ──► agentstack mcp   (cockpit mode)
                       │
          ┌────────────▼──────────────────────────────────────────────┐
          │ Director (orchestrator process, no free shell)            │
          │  L1 policy → L2 local classifier → L3 adaptive router     │
          │  budget guard · context packer · briefs · dispatcher      │
          │  verifier · escalation · high-risk review · telemetry     │
          └───┬───────────┬────────────┬────────────┬─────────────────┘
              │           │            │            │
         qwen (T1)   codex (T2)   agy/gemini (T2)  claude (T3)
              │
   127.0.0.1:8000/v1 ◄── model daemon (launchd / systemd --user)
        --gpu mlx: Ollama MLX | llama.cpp     --gpu cuda: vLLM | llama.cpp

project: .agentstack/{state.json, briefs/, cache/, worktrees/, runs/, logs/}
         AGENTS.md  (CLAUDE.md and GEMINI.md symlink to it)
global:  ~/.agentstack/{config.yaml, models.yaml, telemetry.db}  ← learning spans all repos
```

Config precedence: CLI flags > project `agentstack.yaml` > `~/.agentstack/config.yaml` > built-in defaults.

### Repository layout to create

```
agentstack/
  pyproject.toml   AGENTS.md   README.md
  docs/  BUILD_PROMPT.md  cli-contracts.md  routing.md  troubleshooting.md
  src/agentstack/
    cli.py  config.py  consent.py
    hardware.py                 # OS/arch/RAM/free mem/GPU/VRAM/disk/engines → profile
    models.py                   # model registry loader (models.yaml)
    daemon/  launchd.py  systemd.py
    backends/  base.py  ollama_mlx.py  llamacpp.py  vllm_cuda.py  mlx_vlm.py
    llm/local_client.py         # OpenAI-compatible, structured output, reasoning_effort, semaphore
    director/
      policy.py   rules.py   classifier.py   meta_router.py   budget.py
      context.py  briefs.py  dispatcher.py   verify.py        review.py
      orchestrator.py  fanout.py
    adapters/  base.py  claude_code.py  codex.py  google.py  qwen_local.py  builtin_local.py  fake.py
    workspace/worktrees.py
    telemetry/  db.py  stats.py  web.py
    shell.py                    # Rich REPL to the Director
    mcp_server.py
    eval/golden.py
    templates/  AGENTS.md.j2  agentstack.yaml.j2  mcp.json.j2  worker_preamble.md.j2
    launchers/  macos-quick-action.sh.j2  raycast-agentstack.sh.j2
  data/  models.yaml  profiles.yaml  prices.yaml
  tests/  unit/  integration/  fixtures/cli_outputs/  fixtures/fake_openai_server.py
```

---

## 5. Component specifications

### 5.1 CLI surface

| Command | Behavior |
|---|---|
| `doctor [--smoke] [--bench]` | Report OS, chip, RAM/free memory, GPU/VRAM/compute capability, disk, installed engines, each agent CLI (installed, version, logged in), git, port 8000. Recommend a profile. `--smoke` runs one tiny task per agent (costs tokens, asks first). `--bench` measures local tok/s and classifier latency and writes them to `models.yaml`. |
| `init [path]` | Write `agentstack.yaml`; write `AGENTS.md`, or append a managed section if one exists; symlink `CLAUDE.md`/`GEMINI.md` → `AGENTS.md` unless they hold other content; write `.mcp.json`; create `.agentstack/`; add it to `.gitignore`; auto-detect and confirm the verify command (pytest/ruff, npm test, cargo test, go test, make test). Idempotent. |
| `up [--gpu …] [--engine …] [--detach]` | Ensure the model daemon is running (start it if needed, after consent for any download), wait for `GET /v1/models`, run the memory guard, then open the Director shell unless `--detach`. |
| `down` | Stop a backend started by `up` (it leaves an installed daemon alone unless `--daemon`). |
| `daemon install\|uninstall\|status [--gpu …]` | macOS: write and load `~/Library/LaunchAgents/com.agentstack.model.plist`. Linux: a `systemd --user` unit. Keeps the model warm, bound to `127.0.0.1:8000`. |
| `open <path>` | `init` if needed → `up` → shell. This is what the one-click launchers call. |
| `install-launchers` | Generate `macos-quick-action.sh` (Finder Quick Action / Automator) and `raycast-agentstack.sh` that run `agentstack open` on the selected folder. |
| `shell` | Rich REPL: type tasks in plain language; each shows the routing decision (agent, reasons, estimated cost) and live progress, and asks before any single run above `confirm_above_usd`. |
| `run "<task>" [@agent] [--dry-run] [--readonly] [--max-usd N]` | One-shot lifecycle (§5.10). `@claude/@codex/@google/@local` forces an agent (privacy still applies). `--dry-run` prints the decision and estimate only. |
| `plan "<epic>"` | Fan-out (§5.11). |
| `status [id]` · `merge <id>` · `discard <id>` | Task states; apply or drop a worktree (merge into the current branch; never push). |
| `stats [--since 7d] [--web]` | Spend, tokens, local share, escalation rate, routing accuracy, cost avoided; `--web` serves a local dashboard on 127.0.0.1. |
| `eval [--golden path] --yes` | Replay the golden set (§5.13). |
| `mcp` | MCP server over stdio (§5.12). |

### 5.2 Configuration (`agentstack.yaml`, pydantic-validated, all keys optional)

```yaml
gpu: auto                    # auto | mlx | cuda | none
engine: auto                 # auto | ollama | llamacpp | vllm | mlx_vlm
local_model: qwen4-35b-a3b   # key into models.yaml
director_model: same         # same | <smaller model key>, used only if doctor --bench shows it is faster and accurate enough
google_agent: agy            # agy | gemini
verify: "pytest -q && ruff check ."
confirm_above_usd: 1.00
budgets:
  usd_per_day: { claude: 15, codex: 10, google: 5 }
  calls_per_hour: { claude: 40, codex: 60, google: 60 }   # protects subscription rate limits
  per_task_usd_max: 3
privacy:
  local_only: ["data/plant/**", "**/*.env", "secrets/**"]
  secret_scan: true
routing:
  ladder: [local, codex, claude]
  lateral: { codex: google, google: codex, claude: codex }
  max_escalations: 2
  long_context_tokens: 150000
  category_floor: { window: 20, fail_rate: 0.4 }          # simple learned bias, active from M3
  meta_router: { enabled: true, min_samples: 10, success_threshold: 0.8, explore_rate: 0.05, shadow: true }
  high_risk_review: true      # risk=high diffs get a read-only review by a different provider
  parallel_worktrees: 4
reasoning_effort: { classifier: off, tier0: off, tier1: low }
local: { max_concurrency: auto }  # 1 on ≤32 GB, 2 above
agents:
  claude: { permission_mode: acceptEdits, allowed_tools: "Read,Edit,Write,Bash(git *),Bash(pytest *)" }
  codex:  { sandbox: workspace-write, approval: never }
  google: { mode: plan }      # read-only unless the task is a write task routed by rule
gateway: { enabled: false, url: "http://127.0.0.1:4000" }  # optional LiteLLM; API-key auth only
telemetry: { store_text: false }
```

### 5.3 Hardware, model registry, daemon and backends

- `hardware.py` detects OS/arch, chip, total and free RAM (plus memory pressure on macOS), GPU name/VRAM/compute capability via `nvidia-smi`, free disk, and installed engines (`ollama`, `llama-server`, `docker`, `vllm`).
- `data/models.yaml`, one entry per model: id, engine tags or paths, quantization, artifact digest when known, estimated memory, max context, tool-calling and structured-output support, license, measured tok/s (written by `doctor --bench`).
- `data/profiles.yaml` maps hardware to (engine, model, context cap):
  - Mac ≥48 GB → Qwen4 NVFP4/8-bit, 128k
  - Mac 32 GB → Qwen4 4-bit, 32k, "benchmark first"
  - Mac 16–24 GB → smaller Qwen
  - Nvidia Ada/Hopper/Blackwell ≥48 GB → vLLM FP8
  - Nvidia 24–32 GB → llama.cpp Q4_K_M
  - Ampere → llama.cpp
- **Memory guard:** refuse a profile whose estimated memory + 4 GB exceeds free memory, and propose the next one down, so a local agent never makes macOS swap.
- **One shared model server** for the Director and the tier 1 worker. Never load duplicate large models. Local calls go through a semaphore (`local.max_concurrency`) with a FIFO queue, timeouts and cancellation.
- Every backend implements `start() / stop() / health() / endpoint() / model_id()`, binds only to `127.0.0.1:8000`, and logs to `.agentstack/logs/backend.log`.
- `llm/local_client.py`: `httpx` client for `/v1/chat/completions` with JSON-schema output, the per-backend `reasoning_effort` mapping, streaming, usage capture and retries.

### 5.4 Adapter interface

```python
class AgentResult(BaseModel):
    ok: bool                       # agent finished without error (not the same as verify passing)
    summary: str                   # ≤150 words, from structured output
    files_changed: list[str]
    followups: list[str]
    session_id: str | None
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float | None         # parsed if reported, else estimated from data/prices.yaml
    duration_s: float
    raw_path: Path                 # full stdout/stderr under .agentstack/runs/<task>/<attempt>/
    error_kind: Literal["none","auth","rate_limit","timeout","tool_denied","crash","schema"] = "none"

class Adapter(Protocol):
    name: str
    tier: int
    def available(self) -> bool: ...
    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult: ...
```

Adapter rules:
- Pass argv as a list (never a shell string), use the worktree as `cwd`, and enforce a timeout with process-group kill (SIGINT, then SIGTERM).
- Request the shared worker-result schema `{status, summary, files_changed, followups}` through native flags (`claude --json-schema`, `codex --output-schema`, `agy --json-schema`). Fall back to parsing a fenced JSON block. Derive `files_changed` from `git diff --name-only` regardless, and trust git over the agent.
- Read-only mapping: `claude --permission-mode plan`, `codex --sandbox read-only`, `agy --mode plan --sandbox`.
- Never pass `--dangerously-*` flags unless the config opts in per agent.
- With the gateway enabled, inject base-URL environment variables only for agents using API-key auth.
- In M2, record real outputs (one tiny prompt per CLI, after consent) into `tests/fixtures/cli_outputs/`, redacted, so parsers are tested offline. `fake.py` replays fixtures deterministically for all unit tests.

### 5.5 L1: deterministic policy (`rules.py`, <5 ms, no LLM)

Rules run in this order; each narrows the candidate set or forces a choice:
1. Privacy: the task references, or context selection would include, a `local_only` path, or the secret scanner hits (common key formats, private keys, `.env` content) → **local only, no cloud fallback**. If local fails, stop and explain.
2. Budget: a provider at ≥100% of its daily USD or hourly call budget is removed.
3. Availability: agents that are missing or logged out are removed.
4. An explicit `@agent` tag is honored if it survived 1–3; otherwise the user is told why not.
5. A question with no file reference and fewer than ~40 words → tier 0.
6. Estimated context > `long_context_tokens`, attached images, or "audit/trace/map the repo" → Google agent, read-only.
7. Keywords for review/explain/audit set the read-only flag. Keywords such as docstring/typo/format/commit message/lint suggest tier 1 (a hint passed to L2, not a lock).

The output is a `RouteHint(allowed, forced, readonly, min_tier, reasons[])`.

### 5.6 L2: local classifier (`classifier.py`)

One local call with `reasoning_effort=off` and strict schema output:

```json
{"task_type": "question|edit|bugfix|feature|refactor|test|review|audit|research|docs|ops",
 "complexity": 1, "est_files_touched": 1, "needs_design": false,
 "context_tokens": 0, "risk": "low|medium|high", "multimodal": false,
 "confidence": 0.0, "rationale": "≤25 words"}
```

- Input: task text + git status summary + a ≤2k-token repo-map excerpt. No file contents.
- Tier mapping: 1 → T0, 2 → T1, 3 → T2 (Codex; Google if long-context or multimodal), 4 → T3, 5 → fan-out. Bump one tier when `risk=high`, when `confidence<0.5`, or in security/auth/concurrency/migration code.
- **Category floor (from M3):** if a `task_type` failed at its starting tier in more than `fail_rate` of its last `window` attempts (global telemetry), start it one tier higher.
- If the local model is down, use a heuristic scorer and log `classifier=heuristic`.

### 5.7 L3: adaptive meta-router (`meta_router.py`, M6)

- Beta(successes+1, failures+1) per `(task_type, complexity, agent)` in the global DB, where success means verify passed with no escalation.
- Among L1-allowed agents at or above the L2 tier, choose the one minimizing **expected cost per success = mean_cost / p̂**, subject to `p̂ ≥ success_threshold`. If none qualifies, use L2.
- Override L2 only with ≥`min_samples` in the cell. Explore at `explore_rate`, only toward a cheaper agent, only with >50% budget headroom, never for `risk=high`.
- `shadow: true` for the first week: L3 logs its choice and L2 acts. `stats` shows agreement and counterfactual cost.
- With ≥300 samples, a gradient-boosted model on the same features may replace the Beta table, but only if it beats it on the golden set.

### 5.8 Context packing, briefs and shared state (the main token saver)

- **Repo map:** file tree, language, symbols with line numbers (tree-sitter; `ast` for Python), and a one-line purpose per file written by the local model. Cached per commit at `.agentstack/cache/repomap-<sha>.json` and updated incrementally. Search uses `ripgrep`.
- **Context selection:** rank files by lexical and symbol match to the task plus classifier hints. Workers get **paths and line ranges** and read on demand.
- **Brief** `.agentstack/briefs/<id>.md`, capped at ~1,500 tokens: Goal · Acceptance criteria · Relevant files (path:lines, why) · Constraints · Findings so far (deduplicated) · Decisions · Last failure (trimmed) · Open questions. The local model compresses each worker's result into it.
- **Hand-off:** worker prompt = preamble (§5.9) + "Read `.agentstack/briefs/<id>.md`" + the task. On escalation the next tier gets the updated brief, never the prior transcript.
- **`state.json`:** task graph with id, parent, status (`queued|routing|running|verifying|reviewing|passed|failed|escalated|merged|discarded`), agent, attempts, worktree, brief, timestamps. Written atomically (temp file + rename) under a file lock.
- Analysis agents (e.g. a Google audit) write structured findings into the brief, so implementers don't re-explore the repo.

### 5.9 Worker preamble (≤150 tokens)

"You are one agent in a pipeline. Read the brief. Change only what the task needs, mainly in the listed files. Don't refactor unrelated code. Run the verify command if allowed. End with the structured result: summary ≤150 words, no step narration." Project conventions live in `AGENTS.md`, which every CLI reads natively, so they are never repeated in prompts.

### 5.10 Task lifecycle (`orchestrator.py`)

1. Create the id and brief skeleton → L1 → L2 → (L3) → record the decision with reasons and a cost estimate. Ask for confirmation if the estimate exceeds `confirm_above_usd`.
2. Tier 0 → answer locally and finish.
3. Write task → `git worktree add .agentstack/worktrees/<id> -b agentstack/<id>`. Read-only task → a detached read-only worktree at HEAD.
4. Dispatch → save raw output → parse `AgentResult`.
5. Verify in the worktree with a timeout. Summarize the last 200 lines of any failure locally to ≤300 tokens and store it in the brief.
6. Pass with `risk=high` and `high_risk_review` → a read-only review by a *different* provider. Blocking findings count as a failure.
7. Pass → show diff stat, summary, cost, and `agentstack merge <id>`. Fail → escalate along the ladder (max 2), reusing the worktree so the next agent sees the previous diff. Provider error → lateral. Budget exhausted → stop with a clear message.
8. Record attempts and decisions; update the category-floor and L3 statistics.
9. Follow-ups to the same agent resume its session (`--resume`, `codex exec resume`, `agy --conversation`) to reuse provider prompt caches.

### 5.11 Fan-out for complexity 5 (`fanout.py`)

1. Claude Code in plan mode returns JSON subtasks: goal, acceptance test, file set, dependencies, suggested complexity.
2. The Director checks that parallel subtasks have disjoint file sets (otherwise it serializes them), routes each one independently (mostly tiers 1–2), and runs them in up to `parallel_worktrees` worktrees.
3. Claude Code reviews the combined diff against the epic's criteria and produces the integration commit on `agentstack/<epic>`. The user merges.

### 5.12 MCP server (cockpit mode)

Tools: `route(task)` (dry run), `delegate(task, agent=None, readonly=False) → {task_id, status, summary, files_changed, cost_usd}`, `status(id)`, `brief(id)`, `merge(id)`, `stats(since)`. `init` writes `.mcp.json` with `{"director": {"command": "agentstack", "args": ["mcp"]}}`, plus an `AGENTS.md` section telling interactive Claude Code to delegate tier 1–2 work through `director.delegate`.

### 5.13 Telemetry, stats and evaluation

- Global `~/.agentstack/telemetry.db` (SQLite, WAL). Tables:
  - `tasks(id, repo_hash, parent_id, created_at, text_hash, task_type, complexity, risk, final_agent, status, total_cost_usd, total_tokens, escalations, duration_s)`
  - `decisions(task_id, layer, choice, candidates_json, reasons_json, shadow_choice)`
  - `attempts(task_id, n, agent, tier, readonly, tokens_in, tokens_out, cost_usd, duration_s, ok, verify_passed, review_passed, error_kind)`
  - `bandit(task_type, complexity, agent, alpha, beta, mean_cost)`
  - `budget_ledger(day, hour, provider, usd, calls)`
- Task text is stored only if `telemetry.store_text: true`.
- `stats`: cost per solved task, local share, escalation rate, over-routing rate, L2/L3 agreement, routing latency p50/p95, spend vs budget, and **estimated cost avoided vs an all-Claude baseline** (from `data/prices.yaml`).
- `eval --yes`: replays `.agentstack/golden.yaml` (task, repo ref, verify command, cheapest tier known to pass) in fresh worktrees. Reports routing accuracy, pass rate and cost. Never runs in CI.
- Targets to *measure*, not assume: cost per solved task ≥50% below all-Claude, local share 40–60%, escalation rate <15%, routing latency p95 <1.5 s.

### 5.14 Security

- Worktree isolation; never push; never run destructive git commands on the user's checkout.
- Secrets come only from the environment or keychain, are redacted from logs and fixtures, and the scanner blocks cloud routing.
- Use `claude --bare` (API key) automatically for repos not on the trusted list.
- The local server and the web dashboard bind to `127.0.0.1` only.
- Per-run timeouts, per-task USD caps and process-group cleanup on Ctrl-C.

---

## 6. Token-optimization checklist (every item must be implemented and visible in `stats`)

- [ ] Routing (L1 + L2) costs zero cloud tokens.
- [ ] Classifier and tier 0 use `reasoning_effort=off`; tier 1 uses `low`.
- [ ] Workers get brief + paths/line ranges, never pasted files or transcripts.
- [ ] Conventions live in `AGENTS.md`, not prompts.
- [ ] Native structured output; worker summaries ≤150 words.
- [ ] Session resume on follow-ups.
- [ ] Verify failures trimmed and summarized locally before escalation.
- [ ] Repo map cached per commit, updated incrementally.
- [ ] Fan-out pushes boilerplate to tiers 1–2; Claude plans and reviews.
- [ ] Lateral fallback before escalation; budget counts USD and calls.
- [ ] Brief-vs-no-brief token difference measured (M4).

---

## 7. Milestones — in order; stop after each, report, and wait for my "go"

Each milestone ends with: tests green, `ruff` and `mypy --strict` clean on `src/`, a commit `feat(mN): …`, and a report of ≤200 words (built, verified, deviations, open questions) plus the acceptance checklist.

**M0: Skeleton and contracts.** Scaffolding, `AGENTS.md` (copy §8 into it), config and data models, CLI stubs, CI (lint, types, unit tests). Run `--help`/`--version` for every installed CLI and engine and write `docs/cli-contracts.md`, noting the differences from §2.
*Accept:* `agentstack --help` works; contracts doc exists; CI green.

**M1: Hardware, registry, backends, daemon.** `hardware.py`, `models.yaml`, `profiles.yaml`, Ollama-MLX and vLLM backends (llama.cpp next; mlx_vlm may stay a stub), memory guard, `up`/`down`, `daemon install` (launchd + systemd), `local_client` with structured output, `reasoning_effort` probing and the semaphore. Fake OpenAI server for tests. `doctor --bench`.
*Accept:* on the Mac, `agentstack up --gpu mlx` serves Qwen4 and a schema call returns valid JSON; the CUDA path is tested on Linux or documented as a manual test; oversize profiles are refused.

**M2: Adapters.** Claude, Codex, Google (agy + gemini), Qwen Code, built-in local worker and fake. Structured output, read-only mapping, error classification, raw capture, git-derived `files_changed`. Recorded fixtures.
*Accept:* parsers pass offline; `doctor --smoke` passes for each installed CLI.

**M3: Director v1.** L1, L2, category floor, policy, budget guard, worktrees, verify, escalation, lateral fallback, high-risk review, `run`/`status`/`merge`/`discard`/`--dry-run`, telemetry DB.
*Accept:* fake-adapter tests cover each tier, privacy lock, budget exhaustion, escalation success on the 2nd tier, lateral fallback on rate limit, the max-escalation stop and the category floor. A live demo on a sample repo with 5 tasks routes and verifies end to end.

**M4: Context and briefs.** Repo map + cache, ripgrep/tree-sitter selection, briefs, `state.json`, preamble, brief hand-off, session resume.
*Accept:* measured token comparison, with and without briefs, on the same 5 tasks, shown in `stats`.

**M5: One-click experience.** `init`, `open`, `shell` (Rich REPL with live routing display and the cost-confirm prompt), `install-launchers` (Finder Quick Action, Raycast), MCP server, `stats` + `--web`.
*Accept:* right-click a repo in Finder (or a Raycast hotkey) → Director shell ready; in a fresh clone of an unrelated repo, `agentstack open .` works end to end, and interactive Claude Code can call `director.delegate`.

**M6: Adaptive routing and eval.** L3 in shadow mode, golden-set runner, agreement and counterfactual reporting.
*Accept:* bandit math unit tests (cold start, threshold, exploration limits, none on high risk); `eval --yes` on a 10-task golden set prints the metrics table.

**M7: Fan-out and hardening.** `plan`, disjoint-file check, parallel worktrees, Claude review/merge, signal handling, README, `docs/routing.md`, `docs/troubleshooting.md` (per CLI and engine).
*Accept:* one complexity-5 epic completes with ≥2 parallel subtasks and a reviewed integration branch.

---

## 8. Working rules for you, the coding agent (copy into `AGENTS.md` in M0)

- **Verify, don't guess.** Run each tool's `--help`/`--version` before coding against it; adapt to what it prints and record it in `docs/cli-contracts.md`.
- **Consent before cost.** No paid agent calls, model downloads, image pulls or global installs without my explicit go-ahead in this session. Unit tests and CI use `fake.py` and the fake OpenAI server only.
- **Ask only when it matters.** For a costly-to-reverse choice (data model, config schema, CLI surface), ask one concise question. Otherwise choose the simplest option, note it in the report, and continue.
- **Complete, small, typed.** No placeholder TODOs, no dead code; full type hints; modules under ~400 lines; docstrings on public functions; one behavior per test.
- **Safety.** No destructive git commands on my working tree, no secrets in output or commits, never weaken a sandbox to make a test pass.
- **Be economical.** Read files selectively, don't echo large files, keep reports short.

## 9. Out of scope for v1 (roadmap; don't build now)

Desktop app (Tauri/React), FastAPI service, LangGraph-style durable workflows, OpenTelemetry export, WSL2/Windows, remote or multi-user deployment, fine-tuning the local model. Keep interfaces clean so these can be added later without rewrites.

## 10. Definition of done

- `uv tool install .` → `agentstack doctor` → `agentstack open .` works on an M5 Mac and an Nvidia Linux box; a Finder/Raycast launcher opens the Director shell in one click.
- `run`/`shell` route, execute in worktrees, verify, review high-risk diffs, escalate when needed, report cost; `merge` applies the result.
- Interactive Claude Code delegates through MCP.
- Privacy, consent and budget rules are enforced and tested.
- `stats` and `eval` show measured cost, local share, escalation rate, routing accuracy and cost avoided.
- Docs cover install, profiles, routing tuning, adapter swapping and troubleshooting.

**Start with M0.** Before writing code, restate the M0 plan in ≤10 bullets and list any §2 facts you could not confirm on this machine.