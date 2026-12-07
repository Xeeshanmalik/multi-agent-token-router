"""Shared interfaces of agentstack: the single source every other module imports from.

CHANGES TO THIS FILE (and to `telemetry/schema.sql`) NEED INTEGRATOR APPROVAL. Adapters,
backends, the Director and telemetry are built against these contracts in parallel; changing a
field, a Literal value or a protocol method breaks them. Propose the change, get approval, then
update every implementer and its tests in the same commit.

Contents, by section of docs/BUILD_PROMPT.md:
- §5.4 `TaskSpec`, `AgentResult`, `Adapter`, plus the worker-result schema (`WorkerResult`,
  `worker_result_json_schema`)
- §5.3 `Backend`
- §5.5 to §5.7 `RouteHint`, `ClassifierOutput`, `RoutingDecision`
- §5.8 `TaskStatus`
- §5.13 `telemetry_schema_sql` (the DDL itself lives in `telemetry/schema.sql`)
"""

from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------- names and enums

AgentName = Literal["local", "codex", "google", "claude"]
"""Logical agent names used in routing, budgets and `@agent` tags."""

AGENT_NAMES: tuple[AgentName, ...] = ("local", "codex", "google", "claude")

ErrorKind = Literal["none", "auth", "rate_limit", "timeout", "tool_denied", "crash", "schema"]

DecisionLayer = Literal["policy", "classifier", "heuristic", "meta_router", "forced"]
"""Which router layer made a routing decision (`heuristic` = classifier fallback)."""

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


# ---------------------------------------------------------------------------- tasks and results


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

    status: Literal["done", "partial", "failed"]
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

    @field_validator("summary")
    @classmethod
    def _summary_words(cls, value: str) -> str:
        return _check_word_limit(value, SUMMARY_MAX_WORDS)


# ---------------------------------------------------------------------------- protocols


@runtime_checkable
class Adapter(Protocol):
    """A headless agent CLI wrapped behind one uniform call (§5.4).

    Implementations pass argv as a list, run in `cwd` (a worktree), enforce `task.timeout_s`
    with a process-group kill, and derive `files_changed` from git rather than the agent.
    """

    name: str
    tier: int

    def available(self) -> bool:
        """Return True if the CLI is installed and logged in."""
        ...

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        """Run `task` in `cwd`, read-only if asked, resuming session `resume` if given."""
        ...


@runtime_checkable
class Backend(Protocol):
    """A local inference engine serving an OpenAI-compatible API on 127.0.0.1:8000 (§5.3).

    Implementations log to `.agentstack/logs/backend.log` and never bind a non-loopback address.
    """

    name: str

    def start(self) -> None:
        """Start the server; return once the process is launched (not necessarily healthy)."""
        ...

    def stop(self) -> None:
        """Stop a server this backend started; a no-op if it is not running."""
        ...

    def health(self) -> bool:
        """Return True if `GET /v1/models` answers and lists `model_id()`."""
        ...

    def endpoint(self) -> str:
        """Return the base URL, e.g. `http://127.0.0.1:8000/v1`."""
        ...

    def model_id(self) -> str:
        """Return the model name to send in chat-completion requests."""
        ...


# ---------------------------------------------------------------------------- routing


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


# ---------------------------------------------------------------------------- telemetry

TELEMETRY_SCHEMA_VERSION = 1


def telemetry_schema_sql() -> str:
    """Return the telemetry DDL (`telemetry/schema.sql`), safe to run on every open."""
    return files("agentstack.telemetry").joinpath("schema.sql").read_text(encoding="utf-8")
