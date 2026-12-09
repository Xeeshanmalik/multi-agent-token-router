"""Codex CLI adapter: `codex exec` headless, flags per docs/cli-contracts.md (codex-cli 0.174.0)."""

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentstack.adapters import _common as common
from agentstack.config import CodexAgent
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec, worker_result_json_schema


@dataclass
class _Events:
    """What the JSONL event stream of one run told us."""

    session_id: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cached_in: int = 0
    last_message: str = ""
    errors: list[str] = field(default_factory=list)
    usage_invalid: bool = False


def parse_events(stdout: str) -> _Events:
    """Fold `thread.started`, `turn.completed`, `turn.failed`, `error` and `item.*` events."""
    ev = _Events()
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type", ""))
        if kind == "thread.started":
            session = event.get("thread_id")
            ev.session_id = session if isinstance(session, str) else None
        elif kind == "turn.completed":
            usage = common.as_mapping(event.get("usage"))
            tin = common.token_count(usage.get("input_tokens"))
            tout = common.token_count(usage.get("output_tokens"))
            cached = common.token_count(usage.get("cached_input_tokens", 0))
            if ev.usage_invalid or tin is None or tout is None or cached is None:
                ev.usage_invalid = True
                ev.tokens_in = ev.tokens_out = None
                ev.cached_in = 0
                continue
            ev.tokens_in = (ev.tokens_in or 0) + tin
            ev.tokens_out = (ev.tokens_out or 0) + tout
            ev.cached_in += cached
        elif kind in ("turn.failed", "error"):
            err: Any = event.get("error")
            message = err.get("message") if isinstance(err, dict) else event.get("message")
            ev.errors.append(str(message or err or kind))
        elif kind == "item.completed":
            item = common.as_mapping(event.get("item"))
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                ev.last_message = item["text"]
    return ev


class CodexAdapter:
    """Runs Codex (tier 2). Sandbox comes from config; read-only always uses `read-only`."""

    name = "codex"
    tier = 2

    def __init__(
        self,
        settings: CodexAgent,
        runs_dir: Path,
        *,
        model: str | None = None,
        binary: str = "codex",
    ) -> None:
        self.settings = settings
        self.runs_dir = runs_dir
        self.model = model
        self.binary = binary

    def available(self) -> bool:
        """Return False if the binary or its bounded login-status probe is unavailable."""
        if shutil.which(self.binary) is None:
            return False
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self.binary, "login", "status"], capture_output=True, check=False, timeout=30
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0

    def build_argv(
        self,
        task: TaskSpec,
        readonly: bool,
        resume: str | None,
        schema_file: Path,
        message_file: Path,
    ) -> list[str]:
        """Return the argv. `codex exec resume` has no `-s`, so the sandbox goes via `-c` there."""
        sandbox = "read-only" if readonly else self.settings.sandbox
        approval = f'approval_policy="{self.settings.approval}"'
        argv = [self.binary, "exec"]
        if resume:
            argv += ["resume", "-c", f'sandbox_mode="{sandbox}"']
        else:
            argv += ["-s", sandbox]
        argv += ["-c", approval, "--json", "--output-schema", str(schema_file)]
        argv += ["-o", str(message_file)]
        if self.model:
            argv += ["-m", self.model]
        argv.append("--")
        if resume:
            argv.append(resume)
        argv.append(common.build_prompt(task))
        return argv

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run the task in `cwd` and normalize the outcome."""
        run_dir = common.next_run_dir(self.runs_dir, task.id)
        schema_file = run_dir / "schema.json"
        schema_file.write_text(json.dumps(worker_result_json_schema()), encoding="utf-8")
        message_file = run_dir / "last_message.txt"
        argv = self.build_argv(task, readonly, resume, schema_file, message_file)
        try:
            out = common.run_process(argv, cwd, task.timeout_s)
        finally:
            message = _read(message_file)
            if message_file.is_file():
                message_file.write_text(common.redact(message), encoding="utf-8")
        common.write_raw(run_dir, out)
        files = common.git_changed_files(cwd)
        ev = parse_events(out.stdout)
        message = message or ev.last_message
        error: ErrorKind = common.classify_error(
            out.returncode,
            "\n".join([out.stderr, *ev.errors, message or out.stdout]),
            out.timed_out,
        )
        if error == "none" and ev.errors:
            error = common.classify_error(1, "\n".join(ev.errors))
        worker = common.extract_worker_result(message) if error == "none" else None
        if error == "none" and worker is None:
            error = "schema"
        diagnostic = "\n".join(part for part in [*ev.errors, out.stderr.strip()] if part)
        if out.timed_out:
            diagnostic = f"Codex timed out after {task.timeout_s:g}s.\n{diagnostic}"
        summary = (
            worker.summary
            if worker
            else (
                diagnostic
                or message
                or out.stdout.strip()
                or f"Codex exited with code {out.returncode}."
            )
        )
        return AgentResult(
            ok=error == "none" and worker is not None and worker.status != "failed",
            worker_status=worker.status if worker else None,
            summary=common.truncate_words(common.redact(summary)),
            files_changed=files,
            followups=worker.followups if worker else [],
            session_id=ev.session_id,
            tokens_in=ev.tokens_in,
            tokens_out=ev.tokens_out,
            cost_usd=common.estimate_cost(self.model, ev.tokens_in, ev.tokens_out, ev.cached_in),
            duration_s=out.duration_s,
            raw_path=run_dir,
            error_kind=error,
        )


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
