"""Shared adapter helpers. The public names below are a stable API (B3 builds on them).

- `run_process(argv, cwd, timeout_s, env=None, grace_s=5.0) -> ProcessOutput`: run argv (never a
  shell) in its own process group. On timeout or Ctrl-C the group gets SIGINT, then SIGTERM, then
  SIGKILL, each after `grace_s`.
- `next_run_dir(runs_dir, task_id) -> Path` and `write_raw(run_dir, output) -> None`: raw capture
  under `<runs_dir>/<task>/<attempt>/`, with secrets redacted.
- `git_changed_files(cwd) -> list[str]`: files changed in the worktree according to git.
- `classify_error(returncode, text, timed_out) -> ErrorKind`.
- `build_prompt(task) -> str`: the worker preamble, the brief pointer and the task text.
- `coerce_worker_result(data) -> WorkerResult | None` and `extract_worker_result(text)`: parse the
  shared worker-result schema, falling back to a fenced JSON block.
- `estimate_cost(model, tokens_in, tokens_out, cached_in=0) -> float | None`: from prices.yaml.
- `truncate_words(text, limit)`.
"""

import contextlib
import json
import math
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

from agentstack.cancellation import check_cancelled, current_cancellation
from agentstack.contracts import SUMMARY_MAX_WORDS, ErrorKind, TaskSpec, WorkerResult
from agentstack.workspace.git import git

_PACKAGED_PRICES = Path(str(files("agentstack").joinpath("data", "prices.yaml")))
PRICES_PATH = (
    _PACKAGED_PRICES
    if _PACKAGED_PRICES.is_file()
    else Path(__file__).resolve().parents[3] / "data" / "prices.yaml"
)
PREAMBLE = (
    "You are one agent in a pipeline. Read the brief. Change only what the task needs, mainly in "
    "the listed files. Don't refactor unrelated code. Run the verify command if allowed. End with "
    "the structured result: summary ≤150 words, no step narration."
)


@dataclass(frozen=True)
class ProcessOutput:
    """What a finished (or killed) subprocess produced."""

    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False


def _signal_group(proc: subprocess.Popen[str], sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


def _stop_group(proc: subprocess.Popen[str], grace_s: float) -> tuple[str, str]:
    """Escalate SIGINT -> SIGTERM -> SIGKILL on the process group; return leftover output."""
    out, err = "", ""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        _signal_group(proc, sig)
        try:
            out, err = proc.communicate(timeout=grace_s)
            break
        except subprocess.TimeoutExpired:
            continue
    return out or "", err or ""


def run_process(
    argv: list[str],
    cwd: Path,
    timeout_s: float,
    env: dict[str, str] | None = None,
    grace_s: float = 5.0,
) -> ProcessOutput:
    """Run `argv` in `cwd` with a timeout; a missing binary yields returncode 127."""
    start = time.monotonic()
    check_cancelled()
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
            argv,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return ProcessOutput(127, "", str(exc), time.monotonic() - start)
    try:
        if current_cancellation() is None:
            out, err = proc.communicate(timeout=timeout_s)
        else:
            while True:
                check_cancelled()
                remaining = start + timeout_s - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout_s)
                try:
                    out, err = proc.communicate(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= start + timeout_s:
                        raise
        timed_out = False
    except subprocess.TimeoutExpired:
        out, err = _stop_group(proc, grace_s)
        timed_out = True
    except BaseException:
        _stop_group(proc, grace_s)
        raise
    return ProcessOutput(proc.returncode, out, err, time.monotonic() - start, timed_out)


# ---------------------------------------------------------------------------- raw capture

_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password)(\"?\s*[:=]\s*\"?)[^\s\"',]{8,}"),
]


def redact(text: str) -> str:
    """Replace common secret formats in `text` with `[REDACTED]`."""
    for pattern in _SECRET_PATTERNS[:-1]:
        text = pattern.sub("[REDACTED]", text)
    return _SECRET_PATTERNS[-1].sub(r"\1\2[REDACTED]", text)


def next_run_dir(runs_dir: Path, task_id: str) -> Path:
    """Atomically allocate an absolute `<runs_dir>/<task_id>/<n>`; reject path escapes."""
    if task_id in ("", ".", "..") or any(c in task_id for c in ("/", "\\", "\0")):
        raise ValueError("task_id must be a single directory name")
    root = runs_dir.resolve()
    base = root / task_id
    if base.is_symlink():
        raise ValueError("task run directory must not be a symlink")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    attempt = 1 + max((int(p.name) for p in base.iterdir() if p.name.isdecimal()), default=0)
    while True:
        run_dir = base / str(attempt)
        try:
            run_dir.mkdir(mode=0o700)
        except FileExistsError:
            attempt += 1
        else:
            return run_dir


def write_raw(run_dir: Path, output: ProcessOutput) -> None:
    """Save redacted stdout and stderr of a run next to each other."""
    (run_dir / "stdout.txt").write_text(redact(output.stdout), encoding="utf-8")
    (run_dir / "stderr.txt").write_text(redact(output.stderr), encoding="utf-8")


# ---------------------------------------------------------------------------- git and errors


def git_changed_files(cwd: Path) -> list[str]:
    """Return paths changed against HEAD, untracked files included. Trust git over the agent."""
    proc = git(cwd, "status", "--porcelain=v1", "-z", "--untracked-files=all", check=False)
    if proc.returncode != 0:
        return []
    entries = proc.stdout.split("\0")
    files: list[str] = []
    skip_next = False
    for entry in entries:
        if skip_next:  # the original name of a rename or copy
            skip_next = False
            continue
        if len(entry) < 4:
            continue
        if entry[3:].split("/", 1)[0] != ".agentstack":
            files.append(entry[3:])
        skip_next = entry[0] in "RC" or entry[1] in "RC"
    return sorted(files)


_AUTH = re.compile(
    r"(?i)not logged in|unauthori[sz]ed|\b401\b|invalid api key|authentication|please (log ?in|run)"
    r"|login required|credentials"
)
_RATE = re.compile(r"(?i)rate.?limit|\b429\b|too many requests|overloaded|quota|usage limit")
_DENIED = re.compile(r"(?i)permission denied|tool.{0,20}denied|not allowed|sandbox.{0,20}den")


def classify_error(returncode: int, text: str, timed_out: bool = False) -> ErrorKind:
    """Map an exit code and output text to an `ErrorKind` ("none" when returncode is 0)."""
    if timed_out:
        return "timeout"
    if returncode == 0:
        return "none"
    for kind, pattern in (("auth", _AUTH), ("rate_limit", _RATE), ("tool_denied", _DENIED)):
        if pattern.search(text):
            return kind  # type: ignore[return-value]
    return "crash"


# ---------------------------------------------------------------------------- prompt and schema


def build_prompt(task: TaskSpec) -> str:
    """Return the worker prompt: preamble, a pointer to the brief (never its content), the task."""
    parts = [PREAMBLE]
    if task.brief_path is not None:
        parts.append(f"Read the brief at {task.brief_path}.")
    parts.append(task.text)
    return "\n\n".join(parts)


def truncate_words(text: str, limit: int = SUMMARY_MAX_WORDS) -> str:
    """Cut `text` to at most `limit` words."""
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit])


def coerce_worker_result(data: object) -> WorkerResult | None:
    """Validate a mapping as a `WorkerResult`, truncating an overlong summary; None if invalid."""
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        return None
    fixed = {**data, "summary": truncate_words(data["summary"])}
    try:
        return WorkerResult.model_validate(fixed)
    except ValueError:
        return None


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def extract_worker_result(text: str) -> WorkerResult | None:
    """Parse a worker result from plain JSON text or the last fenced JSON block in `text`."""
    candidates = [text.strip(), *reversed(_FENCE.findall(text))]
    for candidate in candidates:
        with contextlib.suppress(ValueError):
            result = coerce_worker_result(json.loads(candidate))
            if result is not None:
                return result
    return None


# ---------------------------------------------------------------------------- cost


def as_mapping(value: object) -> dict[str, Any]:
    """Return a CLI metadata mapping, or an empty mapping for malformed containers."""
    return value if isinstance(value, dict) else {}


def token_count(value: object) -> int | None:
    """Return a reported non-negative integer; malformed counts remain unknown."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def token_sum(data: dict[str, Any], *keys: str) -> int | None:
    """Sum known token fields, preserving unknown metadata rather than inventing zero usage."""
    if not any(key in data for key in keys):
        return None
    counts = [token_count(data.get(key, 0)) for key in keys]
    if any(count is None for count in counts):
        return None
    return sum(count for count in counts if count is not None)


def reported_cost(value: object) -> float | None:
    """Accept only a finite, non-negative numeric USD amount from CLI metadata."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        amount = float(value)
    except OverflowError:
        return None
    return amount if math.isfinite(amount) and amount >= 0 else None


def estimate_cost(
    model: str | None,
    tokens_in: int | None,
    tokens_out: int | None,
    cached_in: int = 0,
    prices_path: Path = PRICES_PATH,
) -> float | None:
    """Estimate USD from `prices.yaml`; None if the model or token counts are unknown.

    `tokens_in` includes `cached_in`, which is billed at the cached rate when one is listed.
    """
    if model is None or tokens_in is None or tokens_out is None or not prices_path.is_file():
        return None
    data: Any = yaml.safe_load(prices_path.read_text(encoding="utf-8")) or {}
    price = (data.get("models") or {}).get(model)
    if not isinstance(price, dict):
        return None
    input_rate = float(price["input_per_mtok"])
    cached_rate = float(price.get("cached_input_per_mtok", input_rate))
    fresh = max(tokens_in - cached_in, 0)
    total = (
        fresh * input_rate + cached_in * cached_rate + tokens_out * float(price["output_per_mtok"])
    )
    return total / 1_000_000
