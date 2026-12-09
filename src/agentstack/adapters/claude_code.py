"""Claude Code adapter: `claude -p` headless, flags per docs/cli-contracts.md (claude 2.1.337)."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from agentstack.adapters import _common as common
from agentstack.config import ClaudeAgent
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec, worker_result_json_schema

READONLY_TOOLS = "Read,Grep,Glob"


class ClaudeCodeAdapter:
    """Runs Claude Code (tier 3). `trusted=False` adds `--bare` (needs an API key or helper)."""

    name = "claude"
    tier = 3

    def __init__(
        self,
        settings: ClaudeAgent,
        runs_dir: Path,
        *,
        trusted: bool = True,
        model: str | None = None,
        binary: str = "claude",
    ) -> None:
        self.settings = settings
        self.runs_dir = runs_dir
        self.trusted = trusted
        self.model = model
        self.binary = binary

    def available(self) -> bool:
        """Return False if the binary or its bounded auth-status probe is unavailable."""
        if shutil.which(self.binary) is None:
            return False
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self.binary, "auth", "status"],
                capture_output=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0

    def build_argv(self, task: TaskSpec, readonly: bool, resume: str | None) -> list[str]:
        """Return the argv for one run; read-only forces plan mode and read tools."""
        argv = [
            self.binary,
            "-p",
            common.build_prompt(task),
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(worker_result_json_schema()),
            "--permission-prompts",
            "none",
            "--permission-mode",
            "plan" if readonly else self.settings.permission_mode,
            "--allowedTools",
            READONLY_TOOLS if readonly else self.settings.allowed_tools,
        ]
        if task.max_usd is not None:
            argv += ["--max-budget-usd", str(task.max_usd)]
        if self.model:
            argv += ["--model", self.model]
        if resume:
            argv += ["--resume", resume]
        if not self.trusted:
            argv.append("--bare")
        return argv

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run the task in `cwd` and normalize the outcome."""
        run_dir = common.next_run_dir(self.runs_dir, task.id)
        out = common.run_process(self.build_argv(task, readonly, resume), cwd, task.timeout_s)
        common.write_raw(run_dir, out)
        files = common.git_changed_files(cwd)
        data = _load_json(out.stdout)
        error: ErrorKind = common.classify_error(
            out.returncode, f"{out.stderr}\n{_message(data) or out.stdout}", out.timed_out
        )
        if error == "none" and data is not None and data.get("is_error"):
            error = common.classify_error(1, _message(data))
        tokens_in, tokens_out, cached = _tokens(data or {})
        cost = common.reported_cost((data or {}).get("total_cost_usd"))
        if cost is None:
            cost = common.estimate_cost(self.model, tokens_in, tokens_out, cached)
        worker = None
        if error == "none":
            worker = common.coerce_worker_result((data or {}).get("structured_output"))
            if worker is None:
                worker = common.extract_worker_result(_result_text(data))
            if worker is None:
                error = "schema"
        diagnostic = "\n".join(part for part in (_message(data), out.stderr.strip()) if part)
        if out.timed_out:
            diagnostic = f"Claude timed out after {task.timeout_s:g}s.\n{diagnostic}"
        summary = (
            worker.summary
            if worker
            else (diagnostic or out.stdout.strip() or f"Claude exited with code {out.returncode}.")
        )
        return AgentResult(
            ok=error == "none" and worker is not None and worker.status != "failed",
            worker_status=worker.status if worker else None,
            summary=common.truncate_words(common.redact(summary)),
            files_changed=files,
            followups=worker.followups if worker else [],
            session_id=_session_id(data or {}),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            duration_s=out.duration_s,
            raw_path=run_dir,
            error_kind=error,
        )


def _load_json(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _result_text(data: dict[str, Any] | None) -> str:
    result = (data or {}).get("result")
    return result if isinstance(result, str) else ""


def _message(data: dict[str, Any] | None) -> str:
    """The result text plus any error strings the CLI reported."""
    errors = (data or {}).get("errors")
    extra = "; ".join(str(e) for e in errors) if isinstance(errors, list) else ""
    return "\n".join(part for part in (_result_text(data), extra) if part)


def _tokens(data: dict[str, Any]) -> tuple[int | None, int | None, int]:
    """Return (tokens_in, tokens_out, cached_in). Real runs report counts per model in
    `modelUsage` while top-level `usage` can be all zeros, so use it when `usage` has none."""
    usage = common.as_mapping(data.get("usage"))
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    tin = common.token_sum(usage, *keys)
    tout = common.token_sum(usage, "output_tokens")
    cached = common.token_count(usage.get("cache_read_input_tokens")) or 0
    if tin or tout:
        return tin, tout, cached
    models = data.get("modelUsage")
    if not isinstance(models, dict) or not models:
        return tin, tout, cached
    rows = [m for m in models.values() if isinstance(m, dict)]

    def total(*names: str) -> int | None:
        counts = [common.token_sum(row, *names) for row in rows]
        if not counts or any(count is None for count in counts):
            return None
        return sum(count for count in counts if count is not None)

    return (
        total("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"),
        total("outputTokens"),
        total("cacheReadInputTokens") or 0,
    )


def _session_id(data: dict[str, Any]) -> str | None:
    session = data.get("session_id")
    return session if isinstance(session, str) else None
