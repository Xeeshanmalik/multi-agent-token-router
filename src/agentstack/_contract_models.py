"""Coordinator-owned contract records; import their public names from contracts.py."""

from datetime import date
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from agentstack._context_models import TaskContextState
from agentstack._contract_base import AgentName as AgentName
from agentstack._contract_base import AttemptRole as AttemptRole
from agentstack._contract_base import Usd as Usd
from agentstack._contract_base import WorkerStatus as WorkerStatus
from agentstack._contract_base import _Record

AGENT_NAMES: tuple[AgentName, ...] = ("local", "codex", "google", "claude")


ErrorKind = Literal["none", "auth", "rate_limit", "timeout", "tool_denied", "crash", "schema"]


DecisionLayer = Literal["policy", "classifier", "heuristic", "meta_router", "forced"]


SUMMARY_MAX_WORDS = 150


def _check_word_limit(text: str, limit: int) -> str:
    """Return `text` unchanged, or raise ValueError if it has more than `limit` words."""
    if len(text.split()) > limit:
        raise ValueError(f"must be at most {limit} words")
    return text


class TaskStatus(StrEnum):
    """Lifecycle states of a task in `state.json` (§5.8)."""

    QUEUED = "queued"
    ROUTING = "routing"
    RUNNING = "running"
    VERIFYING = "verifying"
    REVIEWING = "reviewing"
    PASSED = "passed"
    FAILED = "failed"
    ESCALATED = "escalated"
    MERGED = "merged"
    DISCARDED = "discarded"


class TaskSpec(BaseModel):
    """What an adapter is asked to do: the task text plus a pointer to its brief."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    brief_path: Path | None = None
    max_usd: float | None = Field(default=None, gt=0)
    timeout_s: float = Field(default=1800.0, gt=0)


class WorkerResult(BaseModel):
    """The structured result every worker must end with (§5.4, §5.9).

    All fields are required and extra keys are forbidden, so the exported JSON Schema is
    accepted by strict structured-output modes (`codex --output-schema`, `claude --json-schema`).
    """

    model_config = ConfigDict(extra="forbid")

    status: WorkerStatus
    summary: str
    files_changed: list[str]
    followups: list[str]

    @field_validator("summary")
    @classmethod
    def _summary_words(cls, value: str) -> str:
        return _check_word_limit(value, SUMMARY_MAX_WORDS)


def worker_result_json_schema() -> dict[str, Any]:
    """Return the JSON Schema passed to agent CLIs to request a `WorkerResult`."""
    return WorkerResult.model_json_schema()


class AgentResult(BaseModel):
    """The normalized outcome of one adapter run (§5.4).

    Adapters truncate agent summaries to `SUMMARY_MAX_WORDS` before building this.
    """

    model_config = ConfigDict(extra="forbid")

    ok: bool
    summary: str
    files_changed: list[str]
    followups: list[str]
    session_id: str | None
    tokens_in: int | None = Field(ge=0)
    tokens_out: int | None = Field(ge=0)
    cost_usd: float | None = Field(ge=0)
    duration_s: float = Field(ge=0)
    raw_path: Path
    error_kind: ErrorKind = "none"
    worker_status: WorkerStatus | None = None

    @field_validator("summary")
    @classmethod
    def _summary_words(cls, value: str) -> str:
        return _check_word_limit(value, SUMMARY_MAX_WORDS)


class RouteHint(BaseModel):
    """Output of the deterministic L1 policy (§5.5)."""

    model_config = ConfigDict(extra="forbid")

    allowed: list[AgentName]
    forced: AgentName | None = None
    readonly: bool = False
    min_tier: int = Field(default=0, ge=0, le=3)
    reasons: list[str] = Field(default_factory=list)


class ClassifierOutput(BaseModel):
    """Strict schema the L2 local classifier must return (§5.6)."""

    model_config = ConfigDict(extra="forbid")

    task_type: Literal[
        "question",
        "edit",
        "bugfix",
        "feature",
        "refactor",
        "test",
        "review",
        "audit",
        "research",
        "docs",
        "ops",
    ]
    complexity: int = Field(ge=1, le=5)
    est_files_touched: int = Field(ge=0)
    needs_design: bool
    context_tokens: int = Field(ge=0)
    risk: Literal["low", "medium", "high"]
    multimodal: bool
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=300)


class RoutingDecision(BaseModel):
    """The Director's final choice for one attempt, as recorded in the `decisions` table.

    `tier` 0 means the Director's own local model answers; `agent` is then "local".
    `fanout` marks a complexity-5 task handed to the fan-out planner (§5.11).
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    layer: DecisionLayer
    agent: AgentName
    tier: int = Field(ge=0, le=3)
    readonly: bool
    fanout: bool = False
    candidates: list[AgentName]
    reasons: list[str]
    classifier: ClassifierOutput | None = None
    shadow_choice: AgentName | None = None
    estimated_cost_usd: float | None = Field(default=None, ge=0)


TELEMETRY_SCHEMA_VERSION = 2


def telemetry_schema_sql() -> str:
    """Return the telemetry DDL (`telemetry/schema.sql`), safe to run on every open."""
    return files("agentstack.telemetry").joinpath("schema.sql").read_text(encoding="utf-8")


class RoutingContext(_Record):
    """Repository references/context; privacy examines it before classifier input is clipped."""

    repo_root: Path
    privacy_uncertain: bool = False
    base_commit: str | None = None
    paths: list[str] = Field(default_factory=list)
    status_summary: str = ""
    repo_map_excerpt: str = ""
    context_tokens: int = Field(default=0, ge=0)
    multimodal: bool = False
    deadline: float | None = Field(default=None, allow_inf_nan=False)


class RunOptions(_Record):
    """Integrator-provided options; approved commands/caps are never granted by task text."""

    forced_agent: AgentName | None = None
    readonly: bool = False
    dry_run: bool = False
    max_usd: Usd | None = None
    approved_verify: str | None = None
    approved_cloud_caps: dict[AgentName, Usd] = Field(default_factory=dict)


class CategorySample(_Record):
    """One terminal starting-tier outcome, newest first within its task category."""

    task_id: str
    task_type: str
    tier: int = Field(ge=0, le=3)
    passed: bool
    created_at: AwareDatetime


class WorkspaceHandle(_Record):
    """Identity of an owned task worktree; managers must verify it against persisted state."""

    task_id: str
    repo_root: Path
    path: Path
    branch: str | None
    base_commit: str
    readonly: bool


class VerifyResult(_Record):
    """Verification evidence; raw logs stay local, with at most 200 failure-tail lines."""

    passed: bool
    returncode: int | None
    timed_out: bool
    duration_s: float = Field(ge=0, allow_inf_nan=False)
    raw_path: Path
    failure_tail: str = Field(default="", max_length=65536)

    @field_validator("failure_tail")
    @classmethod
    def _tail_lines(cls, value: str) -> str:
        if len(value.splitlines()) > 200:
            raise ValueError("failure_tail must contain at most 200 lines")
        return value


class BudgetSnapshot(_Record):
    """Read-only admission preview; reserve must recheck under a write transaction."""

    allowed: list[AgentName]
    reasons: dict[AgentName, str] = Field(default_factory=dict)
    task_remaining_usd: Usd


class BudgetTicket(_Record):
    """Persistent reservation keyed by task/attempt; day/hour are the dispatch local window."""

    id: str
    task_id: str
    n: int = Field(ge=1)
    agent: AgentName
    role: AttemptRole
    day: date
    hour: int = Field(ge=0, le=23)
    reserved_usd: Usd


class AttemptRecord(_Record):
    """Worker/review/tier-0 attempt; n is globally unique and increasing within the task."""

    task_id: str
    n: int = Field(ge=1)
    role: AttemptRole
    decision: RoutingDecision
    result: AgentResult
    verification: VerifyResult | None = None
    review_passed: bool | None = None
    created_at: AwareDatetime


class TaskRecord(_Record):
    """Atomic task-state payload; no original task text or transcripts are embedded."""

    id: str
    repo_root: Path
    status: TaskStatus = TaskStatus.QUEUED
    created_at: AwareDatetime
    updated_at: AwareDatetime
    text_hash: str
    max_usd: Usd
    workspace: WorkspaceHandle | None = None
    decision: RoutingDecision | None = None
    attempts: list[AttemptRecord] = Field(default_factory=list)
    summary: str = ""
    known_cost_usd: Usd = 0
    has_unknown_cost: bool = False
    escalations: int = Field(default=0, ge=0)
    requires_review: bool = False
    review_passed: bool | None = None
    stop_reason: str | None = None
    verified_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    context: TaskContextState | None = None

    @model_validator(mode="after")
    def _context_task(self) -> Self:
        if self.context is not None and self.context.task_id != self.id:
            raise ValueError("task context belongs to another task")
        return self


class BudgetDeniedError(RuntimeError):
    """Admission failed; the message explains the limiting budget or unknown estimate."""


class RouteUnavailableError(RuntimeError):
    """No eligible route exists; never substitute an unavailable or privacy-forbidden agent."""
