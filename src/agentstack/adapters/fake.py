"""Deterministic fake adapter for unit and orchestrator tests (no CLI, model or network).

Script one `FakeOutcome` per call (consumed in order; `default` once the script is empty).
A `pass`/`fail` outcome can write `files` into the run directory, so a real verify command
sees real changes. Outcomes can also be loaded from JSON fixtures.

Read-only runs (`readonly=True`) behave like a real read-only agent: nothing is ever written
and `files_changed` is always empty. An outcome that would have changed files (`files` or
`files_changed`) is refused with `tool_denied`, so orchestrator tests can see a read-only
task that tried to write. Outcomes without file changes replay unchanged.
"""

import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentstack.adapters._common import truncate_words
from agentstack.contracts import AgentResult, ErrorKind, TaskSpec, WorkerStatus

OutcomeKind = Literal[
    "pass", "fail", "rate_limit", "timeout", "auth", "tool_denied", "crash", "schema"
]

_ERROR_KINDS: dict[str, ErrorKind] = {
    "rate_limit": "rate_limit",
    "timeout": "timeout",
    "auth": "auth",
    "tool_denied": "tool_denied",
    "crash": "crash",
    "schema": "schema",
}


class FakeOutcome(BaseModel):
    """What one fake call does. `fail` = the agent reports failure; others are error kinds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: OutcomeKind = "pass"
    worker_status: WorkerStatus | None = "done"
    summary: str = ""
    files: dict[str, str] = Field(default_factory=dict)
    files_changed: list[str] | None = None
    followups: list[str] = Field(default_factory=list)
    tokens_in: int | None = Field(default=100, ge=0)
    tokens_out: int | None = Field(default=50, ge=0)
    cost_usd: float | None = Field(default=0.0, ge=0)
    duration_s: float = Field(default=0.1, ge=0)
    session_id: str | None = None

    @classmethod
    def from_fixture(cls, path: Path) -> "FakeOutcome":
        """Load an outcome from a JSON file holding the same fields."""
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class FakeCall:
    """One recorded call, for assertions."""

    task_id: str
    cwd: Path
    readonly: bool
    resume: str | None


class FakeAdapter:
    """Scriptable `Adapter`. Thread-safe, so fan-out tests can share one instance."""

    def __init__(
        self,
        name: str = "local",
        tier: int = 1,
        script: Sequence[FakeOutcome] = (),
        default: FakeOutcome | None = None,
        is_available: bool = True,
        runs_dir: Path | None = None,
    ) -> None:
        self.name = name
        self.tier = tier
        self.calls: list[FakeCall] = []
        self._script = list(script)
        self._default = default or FakeOutcome()
        self._available = is_available
        self._runs_dir = runs_dir or Path(tempfile.gettempdir()) / "agentstack-fake-runs"
        self._lock = threading.Lock()

    def available(self) -> bool:
        """Return the scripted availability."""
        return self._available

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Replay the next scripted outcome, writing its files into `cwd` when it has any."""
        with self._lock:
            outcome = self._script.pop(0) if self._script else self._default
            self.calls.append(FakeCall(task.id, cwd, readonly, resume))
            number = len(self.calls)
        error = _ERROR_KINDS.get(outcome.kind, "none")
        wants_write = bool(outcome.files or outcome.files_changed)
        denied = readonly and wants_write and error == "none"
        if denied:
            error = "tool_denied"
        written = self._write_files(outcome, cwd) if error == "none" else []
        files_changed = [] if readonly else written or (outcome.files_changed or [])
        raw_path = self._runs_dir / task.id / f"attempt-{number}"
        raw_path.mkdir(parents=True, exist_ok=True)
        (raw_path / "outcome.json").write_text(outcome.model_dump_json(), encoding="utf-8")
        duration = task.timeout_s if outcome.kind == "timeout" else outcome.duration_s
        return AgentResult(
            ok=outcome.kind == "pass" and not denied and outcome.worker_status != "failed",
            worker_status=(
                (outcome.worker_status if outcome.kind == "pass" else "failed")
                if error == "none"
                else None
            ),
            summary=truncate_words(
                "read-only run refused to change files"
                if denied
                else outcome.summary or f"fake {outcome.kind}"
            ),
            files_changed=files_changed,
            followups=outcome.followups,
            session_id=outcome.session_id or resume or f"fake-{self.name}-{number}",
            tokens_in=outcome.tokens_in,
            tokens_out=outcome.tokens_out,
            cost_usd=outcome.cost_usd,
            duration_s=duration,
            raw_path=raw_path,
            error_kind=error,
        )

    @staticmethod
    def _write_files(outcome: FakeOutcome, cwd: Path) -> list[str]:
        root = cwd.resolve()
        written: list[str] = []
        for rel, content in outcome.files.items():
            target = (root / rel).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f"fake outcome writes outside the run directory: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(rel)
        return sorted(written)
