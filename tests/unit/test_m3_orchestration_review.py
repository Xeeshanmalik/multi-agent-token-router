"""High-risk review: a different, separately budgeted, read-only provider must approve."""

from pathlib import Path

import pytest
from test_m3_orchestration_support import (
    FakeRouter,
    Spy,
    build,
    decision_for,
    fake,
)

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config, Routing
from agentstack.contracts import AgentName, AgentResult, TaskSpec, TaskStatus

BLOCK = FakeOutcome(followups=["BLOCKING: the null case is not handled"])


def ladder(
    tmp_path: Path, **scripts: list[FakeOutcome]
) -> dict[tuple[AgentName, int], FakeAdapter]:
    """Cloud-only ladder: the local model is the last-resort reviewer and has its own test."""
    spec: list[tuple[AgentName, int]] = [("codex", 2), ("google", 2), ("claude", 3)]
    return {(a, t): fake(tmp_path, a, t, *scripts.get(f"{a}{t}", [])) for a, t in spec}


def risky(agent: AgentName = "codex", tier: int = 2):  # type: ignore[no-untyped-def]
    return decision_for(agent, tier, risk="high")


class Mutating:
    """A reviewer that ignores read-only and writes a file."""

    def __init__(self, tmp: Path, name: AgentName, tier: int) -> None:
        self.inner = fake(tmp, name, tier, FakeOutcome(files={"hacked.txt": "x"}))
        self.name, self.tier = name, tier

    def available(self) -> bool:
        return True

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        return self.inner.run(task, cwd, False, resume)


def test_high_risk_success_is_approved_by_a_different_provider(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.requires_review is True
    assert record.review_passed is True
    assert [(a.role, a.decision.agent) for a in record.attempts] == [
        ("worker", "codex"),
        ("review", "google"),
    ]


def test_the_review_is_read_only_and_separately_reserved(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, risky())
    h.run()
    assert adapters[("google", 2)].calls[0].readonly is True
    assert [(t.role, t.agent) for t in h.budget.tickets] == [
        ("worker", "codex"),
        ("review", "google"),
    ]
    assert len(h.budget.settlements) == 2


def test_the_review_task_carries_instructions_and_the_remaining_timeout(tmp_path: Path) -> None:
    spy = Spy(fake(tmp_path, "google", 2))
    adapters = ladder(tmp_path)
    adapters[("google", 2)] = spy  # type: ignore[assignment]
    h = build(tmp_path, adapters, risky())
    h.director.run(h.task("fix the bug", timeout_s=100), h.context(), h.options())
    assert "BLOCKING:" in spy.specs[0].text
    assert "fix the bug" in spy.specs[0].text
    assert spy.specs[0].timeout_s == 100.0


def test_review_attempts_record_the_outcome(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), risky())
    record = h.run()
    assert [a.review_passed for a in record.attempts] == [True, True]


def test_low_risk_success_needs_no_review(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("codex", 2, risk="low"))
    record = h.run()
    assert record.requires_review is False
    assert [a.role for a in record.attempts] == ["worker"]


def test_review_can_be_disabled_by_configuration(tmp_path: Path) -> None:
    config = Config(routing=Routing(high_risk_review=False))
    h = build(tmp_path, ladder(tmp_path), risky(), config=config)
    assert [a.role for a in h.run().attempts] == ["worker"]


def test_the_working_provider_never_reviews_its_own_work(tmp_path: Path) -> None:
    adapters = {("codex", 2): fake(tmp_path, "codex", 2)}
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("review_unavailable")
    assert record.review_passed is None
    assert len(adapters[("codex", 2)].calls) == 1


@pytest.mark.parametrize("status", [None, "partial", "failed"])
def test_partial_or_unknown_review_status_cannot_approve(
    tmp_path: Path, status: str | None
) -> None:
    adapters = ladder(tmp_path, google2=[FakeOutcome(worker_status=status)])  # type: ignore[arg-type]
    del adapters[("claude", 3)]
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert record.review_passed is None
    assert (record.stop_reason or "").startswith("review_unavailable")


def test_inconclusive_review_falls_back_to_the_next_reviewer(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[FakeOutcome(worker_status="partial")])
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert [a.decision.agent for a in record.attempts if a.role == "review"] == ["google", "claude"]


def test_reviewer_provider_error_tries_another_reviewer(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[FakeOutcome(kind="rate_limit")])
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.attempts[-1].decision.agent == "claude"


def test_unavailable_reviewers_stop_the_task_unapproved(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("google", 2)] = fake(tmp_path, "google", 2, available=False)
    adapters[("claude", 3)] = fake(tmp_path, "claude", 3, available=False)
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert record.review_passed is None


def test_blocking_findings_count_as_a_failure_and_escalate(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[BLOCK])
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 1
    workers = [a for a in record.attempts if a.role == "worker"]
    assert [a.decision.agent for a in workers] == ["codex", "claude"]
    assert workers[0].review_passed is False
    assert workers[1].review_passed is True
    assert record.review_passed is True


def test_blocking_findings_are_given_to_the_next_worker_in_the_notes(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[BLOCK])
    h = build(tmp_path, adapters, risky())
    h.run()
    notes = (h.repo / ".agentstack" / "notes" / "t1.md").read_text(encoding="utf-8")
    assert "null case is not handled" in notes


def test_blocking_findings_at_the_escalation_limit_stop_unapproved(tmp_path: Path) -> None:
    config = Config(routing=Routing(max_escalations=0))
    h = build(tmp_path, ladder(tmp_path, google2=[BLOCK]), risky(), config=config)
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("max_escalations")
    assert record.review_passed is False


def test_non_blocking_followups_do_not_block_approval(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[FakeOutcome(followups=["consider renaming x"])])
    h = build(tmp_path, adapters, risky())
    assert h.run().status is TaskStatus.PASSED


def test_a_reviewer_that_changes_files_is_detected_and_the_diff_is_kept(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("google", 2)] = Mutating(tmp_path, "google", 2)  # type: ignore[assignment]
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("reviewer_mutated")
    assert record.review_passed is False
    assert (h.repo / "hacked.txt").exists()
    assert adapters[("claude", 3)].calls == []  # type: ignore[attr-defined]


def test_a_reviewer_denied_a_write_is_not_an_approval(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, google2=[FakeOutcome(files={"x.txt": "x"})])
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert (record.stop_reason or "").startswith("reviewer_mutated")
    assert record.status is TaskStatus.FAILED


def test_review_budget_denial_leaves_the_task_unapproved(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), risky())
    h.budget.deny_reserve.update({"google", "claude", "local"})
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("review_unavailable")
    assert [t.role for t in h.budget.tickets] == ["worker"]


def test_the_privacy_guard_is_rechecked_before_the_review(tmp_path: Path) -> None:
    def cloud_then_local(task: TaskSpec, eligible: list[AgentName], n: int) -> list[AgentName]:
        return list(eligible) if n == 0 else [a for a in eligible if a == "local"]

    adapters = ladder(tmp_path)
    adapters[("local", 1)] = fake(tmp_path, "local", 1)
    router = FakeRouter(risky(), allow=cloud_then_local)
    h = build(tmp_path, adapters, risky(), router=router)
    record = h.run()
    reviewers = [a.decision.agent for a in record.attempts if a.role == "review"]
    assert reviewers == ["local"]
    assert adapters[("google", 2)].calls == []
    assert adapters[("claude", 3)].calls == []


def test_verification_fails_closed_before_review_when_diff_cannot_be_fingerprinted(
    tmp_path: Path,
) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, risky())
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    h.workspaces.repo = plain
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("verification_fingerprint_unavailable")
    assert adapters[("google", 2)].calls == []
    assert adapters[("claude", 3)].calls == []


def test_a_second_blocking_review_with_nothing_higher_fails_the_task(tmp_path: Path) -> None:
    second_review_blocks = [FakeOutcome(), BLOCK]  # worker pass, then reviews claude's work
    adapters = ladder(tmp_path, google2=[BLOCK], codex2=second_review_blocks)
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert record.review_passed is False
    assert [a.decision.agent for a in record.attempts if a.role == "review"] == ["google", "codex"]


def test_the_local_model_is_only_the_last_resort_reviewer(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("local", 1)] = fake(tmp_path, "local", 1)
    h = build(tmp_path, adapters, risky())
    record = h.run()
    assert [a.decision.agent for a in record.attempts if a.role == "review"] == ["google"]
    assert adapters[("local", 1)].calls == []


def test_a_privacy_lock_with_no_local_reviewer_leaves_the_task_unapproved(tmp_path: Path) -> None:
    def cloud_then_nothing(task: TaskSpec, eligible: list[AgentName], n: int) -> list[AgentName]:
        return list(eligible) if n == 0 else []

    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, risky(), router=FakeRouter(risky(), allow=cloud_then_nothing))
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert "privacy_locked" in (record.stop_reason or "")
    assert adapters[("google", 2)].calls == []
