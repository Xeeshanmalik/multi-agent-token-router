"""B3 helpers layered on `_common`: lenient JSON loading, raw capture and `AgentResult` assembly.

- `load_json_lenient(text)`: parse JSON, else the last line that parses as an object or array.
- `parse_worker_result(value)`: a dict, JSON string or text with a fenced block -> `WorkerResult`.
- `is_unknown_model(text)`: True if the CLI said the model slug does not exist.
- `save_run(runs_dir, task_id, argv, proc)`: raw capture under `<runs_dir>/<task>/<n>/`.
- `build_result(...)`: assemble an `AgentResult`; `files_changed` always comes from git.
"""

import json
import re
from pathlib import Path
from typing import Any

from agentstack.adapters import _common as common
from agentstack.contracts import AgentResult, ErrorKind, WorkerResult

DEFAULT_RUNS_DIR = Path(".agentstack") / "runs"
_MODEL = re.compile(r"unknown model|invalid model|model not found|unsupported model|no such model")


def is_unknown_model(text: str) -> bool:
    """Return True if `text` says the requested model slug does not exist."""
    return _MODEL.search(text.lower()) is not None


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
        return common.extract_worker_result(value)
    return common.coerce_worker_result(value)


def save_run(runs_dir: Path, task_id: str, argv: list[str], proc: common.ProcessOutput) -> Path:
    """Write redacted stdout/stderr plus run metadata for one attempt; return its directory."""
    run_dir = common.next_run_dir(runs_dir, task_id)
    common.write_raw(run_dir, proc)
    meta = {"argv": [common.redact(a) for a in argv], "returncode": proc.returncode}
    (run_dir / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    return run_dir


def build_result(
    *,
    proc: common.ProcessOutput,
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
    """Assemble an `AgentResult`; a missing structured result is a `schema` error."""
    if error_kind == "none" and parsed is None:
        error_kind = "schema"
    files_changed = common.git_changed_files(cwd)
    if error_kind != "none" or parsed is None:
        return AgentResult(
            ok=False,
            worker_status=parsed.status if parsed else None,
            summary=common.truncate_words(fallback_text) or error_kind,
            files_changed=files_changed,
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
        worker_status=parsed.status,
        summary=parsed.summary,
        files_changed=files_changed,
        followups=parsed.followups,
        session_id=session_id,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        duration_s=proc.duration_s,
        raw_path=raw_path,
    )
