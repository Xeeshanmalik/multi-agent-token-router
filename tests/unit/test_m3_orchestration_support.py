"""Typed in-memory fakes and a harness for the M3 Director unit tests (no test cases here)."""

import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentstack.adapters.fake import FakeAdapter, FakeCall, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import (
    AgentName,
    AgentResult,
    AttemptRecord,
    AttemptRole,
    BudgetDeniedError,
    BudgetSnapshot,
    BudgetTicket,
    CategorySample,
    ClassifierOutput,
    RouteHint,
    RoutingContext,
    RoutingDecision,
    RunOptions,
    TaskRecord,
    TaskSpec,
    VerifyResult,
    WorkspaceHandle,
)
from agentstack.director.orchestrator import Director

TASK_ID = "t1"
CAPS: dict[AgentName, float] = {"codex": 0.5, "google": 0.5, "claude": 0.5}


class FakeClock:
    """A controllable monotonic clock that also yields timezone-aware wall time."""

    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=self.t - 1000.0)


def decision_for(
    agent: AgentName = "local",
    tier: int = 1,
    *,
    risk: str = "low",
    fanout: bool = False,
    readonly: bool = False,
) -> RoutingDecision:
    """A router decision whose classifier carries the given risk."""
    classifier = ClassifierOutput.model_validate(
        {
            "task_type": "bugfix",
            "complexity": 5 if fanout else tier + 1,
            "est_files_touched": 1,
            "needs_design": False,
            "context_tokens": 0,
            "risk": risk,
            "multimodal": False,
            "confidence": 0.9,
            "rationale": "scripted",
        }
    )
    return RoutingDecision(
        task_id=TASK_ID,
        layer="classifier",
        agent=agent,
        tier=tier,
        readonly=readonly,
        fanout=fanout,
        candidates=[agent],
        reasons=["scripted"],
        classifier=classifier,
    )


class FakeRouter:
    """A scripted `RoutingService` that records what it was asked."""

    def __init__(
        self,
        decision: RoutingDecision,
        *,
        allow: Callable[[TaskSpec, list[AgentName], int], list[AgentName]] | None = None,
        readonly: bool = False,
        min_tier: int = 0,
        route_error: Exception | None = None,
    ) -> None:
        self.decision = decision
        self._allow = allow
        self._readonly = readonly
        self._min_tier = min_tier
        self._route_error = route_error
        self.guard_tasks: list[TaskSpec] = []
        self.guard_contexts: list[RoutingContext] = []
        self.guard_eligible: list[list[AgentName]] = []
        self.route_calls: list[tuple[RoutingContext, RunOptions, list[AgentName]]] = []
        self.histories: list[Sequence[CategorySample]] = []

    def guard(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
    ) -> RouteHint:
        allowed = list(eligible)
        if self._allow is not None:
            allowed = self._allow(task, list(eligible), len(self.guard_tasks))
        self.guard_tasks.append(task)
        self.guard_contexts.append(context)
        self.guard_eligible.append(list(eligible))
        return RouteHint(
            allowed=allowed,
            readonly=self._readonly,
            min_tier=self._min_tier,
            reasons=["scripted guard"],
        )

    def route(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
        history: Sequence[CategorySample],
    ) -> RoutingDecision:
        if self._route_error is not None:
            raise self._route_error
        self.route_calls.append((context, options, list(eligible)))
        self.histories.append(history)
        return self.decision


class FakeBudget:
    """An in-memory `BudgetService` that records every reservation and settlement."""

    def __init__(self) -> None:
        self.blocked: set[AgentName] = set()
        self.deny_reserve: set[AgentName] = set()
        self.previews: list[Mapping[AgentName, float | None]] = []
        self.tickets: list[BudgetTicket] = []
        self.settlements: list[tuple[BudgetTicket, AgentResult | None, bool]] = []

    def preview(
        self, task_id: str, estimates: Mapping[AgentName, float | None], task_cap_usd: float
    ) -> BudgetSnapshot:
        self.previews.append(dict(estimates))
        reasons = {
            a: ("estimate unknown" if e is None else "scripted block")
            for a, e in estimates.items()
            if e is None or a in self.blocked
        }
        allowed = [a for a in estimates if a not in reasons]
        return BudgetSnapshot(allowed=allowed, reasons=reasons, task_remaining_usd=task_cap_usd)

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
        if agent in self.deny_reserve:
            raise BudgetDeniedError(f"{agent} daily limit reached")
        ticket = BudgetTicket(
            id=f"r{len(self.tickets) + 1}",
            task_id=task_id,
            n=n,
            agent=agent,
            role=role,
            day=datetime(2026, 1, 1, tzinfo=UTC).date(),
            hour=0,
            reserved_usd=estimate_usd,
        )
        self.tickets.append(ticket)
        return ticket

    def settle(self, ticket: BudgetTicket, result: AgentResult | None, *, started: bool) -> None:
        self.settlements.append((ticket, result, started))


class FakeTasks:
    """An in-memory `TaskStore`."""

    def __init__(self) -> None:
        self.records: dict[str, TaskRecord] = {}
        self.puts: list[TaskRecord] = []

    def put(self, record: TaskRecord) -> None:
        self.puts.append(record)
        self.records[record.id] = record

    def get(self, task_id: str) -> TaskRecord:
        return self.records[task_id]

    def list(self) -> Sequence[TaskRecord]:
        return list(self.records.values())


class FakeWorkspaces:
    """Hands out a real git repository as the 'worktree' and counts preparations."""

    def __init__(self, repo: Path) -> None:
        from agentstack.workspace.git import git as managed_git

        self.repo = repo
        self.base_commit = managed_git(repo, "rev-parse", "HEAD").stdout.strip()
        self.prepared: list[tuple[Path, str, bool]] = []
        self.writable_for_readonly = False

    def prepare(self, repo: Path, task_id: str, readonly: bool) -> WorkspaceHandle:
        self.prepared.append((repo, task_id, readonly))
        return WorkspaceHandle(
            task_id=task_id,
            repo_root=self.repo,
            path=self.repo,
            branch=None if readonly else f"agentstack/{task_id}",
            base_commit=self.base_commit,
            readonly=readonly and not self.writable_for_readonly,
        )

    def merge(self, handle: WorkspaceHandle) -> None:
        raise AssertionError("the Director must never merge")

    def discard(self, handle: WorkspaceHandle) -> None:
        raise AssertionError("the Director must never discard")


class FakeVerifier:
    """Replays scripted verification results (passing once the script runs out)."""

    def __init__(self, tmp: Path, script: Sequence[VerifyResult] = ()) -> None:
        self._script = list(script)
        self._tmp = tmp
        self.calls: list[tuple[Path, str, float]] = []

    def run(self, cwd: Path, approved_command: str, timeout_s: float) -> VerifyResult:
        self.calls.append((cwd, approved_command, timeout_s))
        if self._script:
            return self._script.pop(0)
        return verify_ok(self._tmp)


def verify_ok(tmp: Path) -> VerifyResult:
    return VerifyResult(passed=True, returncode=0, timed_out=False, duration_s=0.1, raw_path=tmp)


def verify_failed(tmp: Path, tail: str = "FAILED test_x\nassert 1 == 2") -> VerifyResult:
    return VerifyResult(
        passed=False,
        returncode=1,
        timed_out=False,
        duration_s=0.1,
        raw_path=tmp,
        failure_tail=tail,
    )


class FakeTelemetry:
    """Records what the Director reports; history is scripted."""

    def __init__(self) -> None:
        self.begun: list[tuple[TaskSpec, TaskRecord]] = []
        self.decisions: list[RoutingDecision] = []
        self.attempts: list[AttemptRecord] = []
        self.finished: list[TaskRecord] = []
        self.history: list[CategorySample] = []
        self.history_calls: list[tuple[str | None, int]] = []

    def begin(self, task: TaskSpec, record: TaskRecord) -> None:
        self.begun.append((task, record))

    def record_decision(self, decision: RoutingDecision) -> None:
        self.decisions.append(decision)

    def record_attempt(self, attempt: AttemptRecord) -> None:
        self.attempts.append(attempt)

    def finish(self, record: TaskRecord) -> None:
        self.finished.append(record)

    def category_history(self, task_type: str | None, window: int) -> Sequence[CategorySample]:
        self.history_calls.append((task_type, window))
        return list(self.history)


def git(path: Path, *args: str) -> None:
    """Run a git command in `path`, failing loudly."""
    subprocess.run(  # noqa: S603 - fixed argv in tests
        ["git", "-C", str(path), *args],  # noqa: S607
        check=True,
        capture_output=True,
    )


def init_repo(path: Path) -> Path:
    """Create a git repository with one commit at `path`."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "T")
    git(path, "config", "commit.gpgsign", "false")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


def fake(
    tmp: Path, agent: AgentName, tier: int, *outcomes: FakeOutcome, available: bool = True
) -> FakeAdapter:
    """A `FakeAdapter` scripted with `outcomes` (passing by default)."""
    return FakeAdapter(
        name=agent, tier=tier, script=list(outcomes), is_available=available, runs_dir=tmp / "runs"
    )


class Spy:
    """Wraps an adapter and keeps the exact TaskSpec each call received."""

    def __init__(self, inner: FakeAdapter) -> None:
        self.inner = inner
        self.name = inner.name
        self.tier = inner.tier
        self.specs: list[TaskSpec] = []

    def available(self) -> bool:
        return self.inner.available()

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        self.specs.append(task)
        return self.inner.run(task, cwd, readonly, resume)

    @property
    def calls(self) -> list[FakeCall]:
        return self.inner.calls


@dataclass
class Harness:
    """A Director wired to fakes, plus handles on every fake for assertions."""

    director: Director
    router: FakeRouter
    budget: FakeBudget
    workspaces: FakeWorkspaces
    tasks: FakeTasks
    verifier: FakeVerifier
    telemetry: FakeTelemetry
    clock: FakeClock
    repo: Path
    adapters: dict[tuple[AgentName, int], object]
    confirmations: list[tuple[AgentName, float]] = field(default_factory=list)
    summaries: list[tuple[str, int, float | None]] = field(default_factory=list)

    def task(self, text: str = "fix the bug", **kwargs: object) -> TaskSpec:
        return TaskSpec.model_validate({"id": TASK_ID, "text": text, **kwargs})

    def context(self, **kwargs: object) -> RoutingContext:
        return RoutingContext.model_validate({"repo_root": self.repo, **kwargs})

    def options(self, **kwargs: object) -> RunOptions:
        base: dict[str, object] = {"approved_verify": "pytest -q", "approved_cloud_caps": CAPS}
        return RunOptions.model_validate({**base, **kwargs})

    def run(
        self,
        text: str = "fix the bug",
        *,
        task_kwargs: Mapping[str, object] | None = None,
        **opts: object,
    ) -> TaskRecord:
        return self.director.run(
            self.task(text, **(task_kwargs or {})), self.context(), self.options(**opts)
        )


def build(
    tmp: Path,
    adapters: Mapping[tuple[AgentName, int], object],
    decision: RoutingDecision,
    *,
    config: Config | None = None,
    router: FakeRouter | None = None,
    verifier: FakeVerifier | None = None,
    confirm: bool = True,
    summary: str = "summarized failure",
) -> Harness:
    """Wire a Director to fakes over a fresh git repository."""
    repo = init_repo(tmp / "repo")
    clock = FakeClock()
    harness_router = router or FakeRouter(decision)
    budget, tasks, telemetry = FakeBudget(), FakeTasks(), FakeTelemetry()
    workspaces = FakeWorkspaces(repo)
    harness_verifier = verifier or FakeVerifier(tmp)
    confirmations: list[tuple[AgentName, float]] = []
    summaries: list[tuple[str, int, float | None]] = []

    def confirm_paid(agent: AgentName, estimate: float) -> bool:
        confirmations.append((agent, estimate))
        return confirm

    def summarize(text: str, max_tokens: int, deadline: float | None) -> str:
        summaries.append((text, max_tokens, deadline))
        return summary

    director = Director(
        config=config or Config(),
        router=harness_router,
        budget=budget,
        workspaces=workspaces,
        tasks=tasks,
        verifier=harness_verifier,
        telemetry=telemetry,
        adapters=adapters,  # type: ignore[arg-type]
        confirm_paid=confirm_paid,
        summarize=summarize,
        monotonic=clock.monotonic,
        now=clock.now,
    )
    return Harness(
        director=director,
        router=harness_router,
        budget=budget,
        workspaces=workspaces,
        tasks=tasks,
        verifier=harness_verifier,
        telemetry=telemetry,
        clock=clock,
        repo=repo,
        adapters=dict(adapters),
        confirmations=confirmations,
        summaries=summaries,
    )
