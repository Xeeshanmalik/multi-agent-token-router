"""Coordinator-owned service protocols; consumers import only from contracts.py."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from agentstack._contract_models import (
    AgentName,
    AgentResult,
    AttemptRecord,
    AttemptRole,
    BudgetSnapshot,
    BudgetTicket,
    CategorySample,
    RouteHint,
    RoutingContext,
    RoutingDecision,
    RunOptions,
    TaskRecord,
    TaskSpec,
    VerifyResult,
    WorkspaceHandle,
)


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


@runtime_checkable
class RoutingService(Protocol):
    """B1: deterministic guard and local/heuristic routing, with no durable side effects."""

    def guard(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
    ) -> RouteHint:
        """Narrow eligibility, enforcing privacy before forced choices or classification."""
        ...

    def route(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
        history: Sequence[CategorySample],
    ) -> RoutingDecision:
        """Choose one permitted initial route or raise RouteUnavailableError."""
        ...


@runtime_checkable
class BudgetService(Protocol):
    """B2: persistent admission; all USD/call windows include unsettled reservations."""

    def preview(
        self, task_id: str, estimates: Mapping[AgentName, float | None], task_cap_usd: float
    ) -> BudgetSnapshot:
        """Read eligibility without creating reservations or charging calls."""
        ...

    def reserve(
        self,
        task_id: str,
        n: int,
        agent: AgentName,
        estimate_usd: float,
        task_cap_usd: float,
        *,
        role: AttemptRole = "worker",
    ) -> BudgetTicket:
        """Recheck and atomically reserve, or raise BudgetDeniedError; estimates must be known."""
        ...

    def settle(self, ticket: BudgetTicket, result: AgentResult | None, *, started: bool) -> None:
        """Settle exactly once; started unknown cost retains its reservation, never zero."""
        ...


@runtime_checkable
class TaskStore(Protocol):
    """B2: project-local state.json, guarded by an interprocess lock and atomic replacement."""

    def put(self, record: TaskRecord) -> None:
        """Persist one task without losing concurrently updated other tasks."""
        ...

    def get(self, task_id: str) -> TaskRecord:
        """Load a task or raise KeyError without probing arbitrary paths."""
        ...

    def list(self) -> Sequence[TaskRecord]:
        """List persisted tasks, newest first."""
        ...


@runtime_checkable
class WorkspaceManager(Protocol):
    """B2: source checkout protection and owned-worktree validation on every mutation."""

    def prepare(self, repo: Path, task_id: str, readonly: bool) -> WorkspaceHandle:
        """Create an owned worktree at HEAD; detached for read-only work."""
        ...

    def merge(self, handle: WorkspaceHandle) -> None:
        """Reload TaskStore; require passed/review-approved state and a safe matching base."""
        ...

    def discard(self, handle: WorkspaceHandle) -> None:
        """Remove only the explicitly selected, persisted managed task worktree/branch."""
        ...


@runtime_checkable
class Verifier(Protocol):
    """B2: deterministic execution of an integrator-approved command, never task prose."""

    def run(self, cwd: Path, approved_command: str, timeout_s: float) -> VerifyResult:
        """Capture logs, bound runtime/process group, and cap the failure tail."""
        ...


@runtime_checkable
class TelemetryStore(Protocol):
    """B2: default text-free SQLite recording against the coordinator-owned migration."""

    def begin(self, task: TaskSpec, record: TaskRecord) -> None:
        """Record task metadata; store original text only on explicit store_text opt-in."""
        ...

    def record_decision(self, decision: RoutingDecision) -> None:
        """Record the route and its reasons without prompt/transcript content."""
        ...

    def record_attempt(self, attempt: AttemptRecord) -> None:
        """Idempotently persist attempt and later verification/review evidence."""
        ...

    def finish(self, record: TaskRecord) -> None:
        """Record terminal metadata and whether total cost remains partially unknown."""
        ...

    def category_history(self, task_type: str | None, window: int) -> Sequence[CategorySample]:
        """Return newest starting outcomes; None selects up to window for EACH task type."""
        ...
