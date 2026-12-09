"""Temporary adapter helpers for B3, until B2's `_common.py` merges (then delete this file).

Public API (kept small so the switch to `_common.py` is a rename):
- `run_argv`: run an argv list with a timeout and process-group kill -> `ProcResult`.
- `git_changed_files`: files changed in `cwd` according to git (trust git over the agent).
- `classify_error`, `is_unknown_model`: map exit code and output text to an `ErrorKind`.
- `build_prompt`: worker preamble + brief pointer + task text.
- `save_raw`: write raw stdout/stderr under a per-attempt directory.
- `load_json_lenient`, `parse_worker_result`, `truncate_words`: output parsing.
- `build_result`: assemble an `AgentResult` from parsed pieces.
"""

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agentstack.contracts import (
    SUMMARY_MAX_WORDS,
    AgentResult,
    ErrorKind,
    TaskSpec,
    WorkerResult,
)

PREAMBLE = (
    "You are one agent in a pipeline. Read the brief. Change only what the task needs, mainly "
    "in the listed files. Don't refactor unrelated code. Run the verify command if allowed. "
    "End with the structured result: summary <=150 words, no step narration."
)
DEFAULT_RUNS_DIR = Path(tempfile.gettempdir()) / "agentstack-runs"
_KILL_GRACE_S = 5.0
_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


@dataclass(frozen=True)
class ProcResult:
    """Outcome of one subprocess run."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


def _signal_group(proc: "subprocess.Popen[str]", sig: signal.Signals) -> bool:
    """Send `sig` to the process group; return False if it is already gone."""
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        return False
    return True


def _terminate(proc: "subprocess.Popen[str]") -> None:
    """Stop the process group: SIGINT, then SIGTERM, then SIGKILL."""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        if not _signal_group(proc, sig):
            return
        try:
            proc.wait(timeout=_KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            continue
        return


def run_argv(
    argv: list[str], cwd: Path, env: dict[str, str] | None, timeout_s: float
) -> ProcResult:
    """Run `argv` (never through a shell) in `cwd`, killing its process group on timeout."""
    start = time.monotonic()
    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return ProcResult(127, "", f"cannot start {argv[0]}: {exc}", False, 0.0)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate(proc)
        out, err = proc.communicate()
    return ProcResult(proc.returncode, out or "", err or "", timed_out, time.monotonic() - start)


def git_changed_files(cwd: Path) -> list[str]:
    """Return tracked changes vs HEAD plus untracked files in `cwd`, relative to `cwd`."""
    names: set[str] = set()
    for args in (
        ["diff", "--name-only", "--relative", "HEAD"],
        ["ls-files", "--others", "--exclude-standard"],
    ):
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(cwd), *args],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 0:
            names.update(line for line in done.stdout.splitlines() if line)
    return sorted(n for n in names if not n.startswith(".agentstack/"))


_AUTH = re.compile(r"not logged in|unauthenticated|unauthori[sz]ed|\b401\b|sign in|log ?in|api key")
_RATE = re.compile(r"rate.?limit|\b429\b|quota|resource.?exhausted|too many requests")
_DENIED = re.compile(r"permission denied|denied by|not permitted|tool.{0,20}denied")
_MODEL = re.compile(r"unknown model|invalid model|model not found|unsupported model|no such model")


def is_unknown_model(text: str) -> bool:
    """Return True if `text` says the requested model slug does not exist."""
    return _MODEL.search(text.lower()) is not None


def classify_error(returncode: int, text: str, timed_out: bool) -> ErrorKind:
    """Classify a run from its exit code and combined output text."""
    if timed_out:
        return "timeout"
    if returncode == 0:
        return "none"
    lowered = text.lower()
    if _AUTH.search(lowered):
        return "auth"
    if _RATE.search(lowered):
        return "rate_limit"
    if _DENIED.search(lowered):
        return "tool_denied"
    return "crash"


def build_prompt(task: TaskSpec, cwd: Path) -> str:
    """Return preamble + a pointer to the brief (never its content) + the task text."""
    parts = [PREAMBLE]
    if task.brief_path is not None:
        try:
            shown = task.brief_path.resolve().relative_to(cwd.resolve())
        except ValueError:
            shown = task.brief_path
        parts.append(f"Read the brief at {shown}.")
    parts.append(f"Task: {task.text}")
    return "\n\n".join(parts)


def save_raw(runs_dir: Path, task_id: str, argv: list[str], proc: ProcResult) -> Path:
    """Write stdout, stderr and argv for one attempt; return the attempt directory."""
    base = runs_dir / task_id
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="attempt-", dir=base))
    (path / "stdout.txt").write_text(proc.stdout, encoding="utf-8")
    (path / "stderr.txt").write_text(proc.stderr, encoding="utf-8")
    meta = {"argv": argv, "returncode": proc.returncode, "timed_out": proc.timed_out}
    (path / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    return path


def truncate_words(text: str, limit: int = SUMMARY_MAX_WORDS) -> str:
    """Return `text` cut to at most `limit` words."""
    words = text.split()
    return text.strip() if len(words) <= limit else " ".join(words[:limit])


def load_json_lenient(text: str) -> Any | None:
    """Parse `text` as JSON, else the last line that parses as a JSON object or array."""
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass
    for line in reversed(text.strip().splitlines()):
        if line.lstrip().startswith(("{", "[")):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def parse_worker_result(value: Any) -> WorkerResult | None:
    """Build a `WorkerResult` from a dict, a JSON string or text with a fenced JSON block."""
    if isinstance(value, str):
        fenced = _FENCE.findall(value)
        value = load_json_lenient(fenced[-1] if fenced else value)
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("summary"), str):
        value = {**value, "summary": truncate_words(value["summary"])}
    try:
        return WorkerResult.model_validate(value)
    except ValidationError:
        return None


def build_result(
    *,
    proc: ProcResult,
    parsed: WorkerResult | None,
    error_kind: ErrorKind,
    fallback_text: str,
    cwd: Path,
    raw_path: Path,
    session_id: str | None,
    tokens_in: int | None,
    tokens_out: int | None,
    cost_usd: float | None,
) -> AgentResult:
    """Assemble an `AgentResult`; `files_changed` always comes from git, not the agent."""
    if error_kind == "none" and parsed is None:
        error_kind = "schema"
    if error_kind != "none" or parsed is None:
        return AgentResult(
            ok=False,
            summary=truncate_words(fallback_text) or error_kind,
            files_changed=git_changed_files(cwd),
            followups=[],
            session_id=session_id,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost_usd,
            duration_s=proc.duration_s,
            raw_path=raw_path,
            error_kind=error_kind,
        )
    return AgentResult(
        ok=parsed.status != "failed",
        summary=parsed.summary,
        files_changed=git_changed_files(cwd),
        followups=parsed.followups,
        session_id=session_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        duration_s=proc.duration_s,
        raw_path=raw_path,
    )
