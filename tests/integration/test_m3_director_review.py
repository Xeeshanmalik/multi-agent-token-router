"""High-risk independent review over real worktrees, state, budget and telemetry."""

from pathlib import Path

import pytest
from test_m3_director_support import Env, fake, make_env, writes

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.contracts import AgentName, AgentResult, TaskSpec, TaskStatus
from agentstack.workspace.errors import WorkspaceError

RISKY = "migrate the auth database schema and rotate credentials"
BLOCK = FakeOutcome(followups=["BLOCKING: the migration is not reversible"])


def cloud(tmp: Path, **scripts: list[FakeOutcome]) -> dict[tuple[AgentName, int], FakeAdapter]:
    spec: list[tuple[AgentName, int]] = [("codex", 2), ("google", 2), ("claude", 3)]
    defaults = {"claude3": [writes()]}
    return {
        (a, t): fake(tmp, a, t, *{**defaults, **scripts}.get(f"{a}{t}", [FakeOutcome()]))
        for a, t in spec
    }


class Mutating:
    """A reviewer that ignores read-only and writes into the worktree it was given."""

    name: AgentName = "codex"
    tier = 2

    def available(self) -> bool:
        return True

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        (cwd / "hacked.txt").write_text("changed by reviewer\n", encoding="utf-8")
        return FakeAdapter(name="codex", tier=2, runs_dir=cwd.parent / "r").run(
            task, cwd, False, resume
        )


def worktree(env: Env) -> Path:
    return env.repo / ".agentstack" / "worktrees" / "t1"


def test_high_risk_work_is_approved_by_a_different_provider_and_merges(tmp_path: Path) -> None:
    adapters = cloud(tmp_path)
    env = make_env(tmp_path, adapters)
    record = env.run(RISKY)
    assert record.status is TaskStatus.PASSED
    assert record.requires_review is True
    assert record.review_passed is True
    assert [(a.role, a.decision.agent) for a in record.attempts] == [
        ("worker", "claude"),
        ("review", "codex"),
    ]
    assert adapters[("codex", 2)].calls[0].readonly is True
    assert env.rows("SELECT role, agent FROM budget_reservations ORDER BY n") == [
        ("worker", "claude"),
        ("review", "codex"),
    ]
    assert record.workspace is not None
    env.workspaces.merge(record.workspace)
    assert (env.repo / "result.txt").exists()


def test_review_outcome_is_recorded_in_telemetry(tmp_path: Path) -> None:
    env = make_env(tmp_path, cloud(tmp_path))
    env.run(RISKY)
    assert env.rows("SELECT n, role, agent, review_passed FROM attempts ORDER BY n") == [
        (1, "worker", "claude", 1),
        (2, "review", "codex", 1),
    ]


def test_unavailable_review_leaves_the_task_unapproved_and_unmergeable(tmp_path: Path) -> None:
    adapters = {("claude", 3): fake(tmp_path, "claude", 3, writes())}
    env = make_env(tmp_path, adapters)
    record = env.run(RISKY)
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("review_unavailable")
    assert record.review_passed is None
    assert (worktree(env) / "result.txt").exists()  # the diff is kept for diagnosis
    assert record.workspace is not None
    with pytest.raises(WorkspaceError):
        env.workspaces.merge(record.workspace)
    assert not (env.repo / "result.txt").exists()


def test_partial_review_status_is_not_approval(tmp_path: Path) -> None:
    adapters = cloud(tmp_path, codex2=[FakeOutcome(worker_status="partial")])
    del adapters[("google", 2)]
    env = make_env(tmp_path, adapters)
    record = env.run(RISKY)
    assert record.status is TaskStatus.FAILED
    assert record.review_passed is None


def test_unknown_review_status_is_not_approval(tmp_path: Path) -> None:
    adapters = cloud(tmp_path, codex2=[FakeOutcome(worker_status=None)])
    del adapters[("google", 2)]
    env = make_env(tmp_path, adapters)
    assert env.run(RISKY).status is TaskStatus.FAILED


def test_blocking_findings_fail_the_task_and_count_against_the_starting_tier(
    tmp_path: Path,
) -> None:
    env = make_env(tmp_path, cloud(tmp_path, codex2=[BLOCK, BLOCK]))
    record = env.run(RISKY)
    assert record.status is TaskStatus.FAILED
    assert record.review_passed is False
    assert env.rows("SELECT review_passed FROM attempts WHERE role='worker' AND n=1") == [(0,)]
    starting = env.telemetry.category_history(None, 5)
    assert [(s.task_id, s.passed) for s in starting] == [("t1", False)]


def test_a_reviewer_that_changes_the_worktree_is_detected_and_its_diff_kept(
    tmp_path: Path,
) -> None:
    adapters: dict[tuple[AgentName, int], FakeAdapter] = cloud(tmp_path)
    adapters[("codex", 2)] = Mutating()  # type: ignore[assignment]
    del adapters[("google", 2)]
    env = make_env(tmp_path, adapters)
    record = env.run(RISKY)
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("reviewer_mutated")
    assert record.review_passed is False
    assert (worktree(env) / "hacked.txt").exists()
    assert (worktree(env) / "result.txt").exists()
    assert record.workspace is not None
    with pytest.raises(WorkspaceError):
        env.workspaces.merge(record.workspace)


def test_a_private_high_risk_task_cannot_be_reviewed_by_a_cloud_provider(tmp_path: Path) -> None:
    adapters = cloud(tmp_path)
    adapters[("local", 1)] = fake(tmp_path, "local", 1, writes())
    env = make_env(tmp_path, adapters)
    record = env.run("migrate the auth database schema and rotate the credentials in .env")
    assert record.requires_review is True
    assert record.status is TaskStatus.FAILED
    assert all(not a.calls for a in adapters.values() if a.name != "local")
    assert (record.stop_reason or "").startswith("review_unavailable")
