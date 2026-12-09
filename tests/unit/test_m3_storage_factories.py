"""Builders for contract records used by the B2 tests (no tests inside)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentstack.contracts import (
    AgentName,
    AgentResult,
    AttemptRecord,
    AttemptRole,
    ClassifierOutput,
    RoutingDecision,
    TaskRecord,
    TaskSpec,
    TaskStatus,
    VerifyResult,
    WorkerStatus,
    WorkspaceHandle,
)

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def make_task(task_id: str = "t1", text: str = "ORIGINAL-TASK-TEXT-123") -> TaskSpec:
    return TaskSpec(id=task_id, text=text)


def make_record(
    task_id: str = "t1",
    *,
    status: TaskStatus = TaskStatus.QUEUED,
    max_usd: float = 3.0,
    minutes: int = 0,
    repo_root: Path = Path("/nonexistent/repo"),
    workspace: WorkspaceHandle | None = None,
    requires_review: bool = False,
    review_passed: bool | None = None,
    known_cost_usd: float = 0.0,
    has_unknown_cost: bool = False,
    attempts: list[AttemptRecord] | None = None,
) -> TaskRecord:
    return TaskRecord(
        id=task_id,
        repo_root=repo_root,
        status=status,
        created_at=T0 + timedelta(minutes=minutes),
        updated_at=T0 + timedelta(minutes=minutes, seconds=30),
        text_hash="digest",
        max_usd=max_usd,
        workspace=workspace,
        requires_review=requires_review,
        review_passed=review_passed,
        known_cost_usd=known_cost_usd,
        has_unknown_cost=has_unknown_cost,
        attempts=attempts or [],
    )


def make_decision(
    task_id: str = "t1",
    agent: AgentName = "codex",
    tier: int = 2,
    *,
    task_type: str | None = "bugfix",
    readonly: bool = False,
) -> RoutingDecision:
    classifier = None
    if task_type is not None:
        classifier = ClassifierOutput(
            task_type=task_type,  # type: ignore[arg-type]
            complexity=3,
            est_files_touched=1,
            needs_design=False,
            context_tokens=10,
            risk="low",
            multimodal=False,
            confidence=0.9,
            rationale="test",
        )
    return RoutingDecision(
        task_id=task_id,
        layer="classifier",
        agent=agent,
        tier=tier,
        readonly=readonly,
        candidates=[agent],
        reasons=["test"],
        classifier=classifier,
    )


def make_result(
    cost: float | None = 0.5,
    *,
    ok: bool = True,
    status: WorkerStatus | None = "done",
) -> AgentResult:
    return AgentResult(
        ok=ok,
        summary="done",
        files_changed=[],
        followups=[],
        session_id=None,
        tokens_in=10,
        tokens_out=5,
        cost_usd=cost,
        duration_s=1.0,
        raw_path=Path("/nonexistent/raw"),
        worker_status=status,
    )


def make_attempt(
    task_id: str = "t1",
    n: int = 1,
    *,
    role: AttemptRole = "worker",
    agent: AgentName = "codex",
    tier: int = 2,
    cost: float | None = 0.5,
    ok: bool = True,
    status: WorkerStatus | None = "done",
    verify: bool | None = True,
    review: bool | None = None,
    readonly: bool = False,
    task_type: str | None = "bugfix",
) -> AttemptRecord:
    verification = None
    if verify is not None:
        verification = VerifyResult(
            passed=verify,
            returncode=0 if verify else 1,
            timed_out=False,
            duration_s=1.0,
            raw_path=Path("/nonexistent/v"),
        )
    return AttemptRecord(
        task_id=task_id,
        n=n,
        role=role,
        decision=make_decision(task_id, agent, tier, task_type=task_type, readonly=readonly),
        result=make_result(cost, ok=ok, status=status),
        verification=verification,
        review_passed=review,
        created_at=T0,
    )
