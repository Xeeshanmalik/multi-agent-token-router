"""Tiers, completion rules, verification, escalation, lateral fallback and bounds."""

from pathlib import Path

import pytest
from test_m3_orchestration_support import (
    FakeVerifier,
    Spy,
    build,
    decision_for,
    fake,
    verify_failed,
)

from agentstack.adapters.fake import FakeOutcome
from agentstack.config import Config, Routing
from agentstack.contracts import TaskStatus


def ladder(tmp_path: Path, **scripts: list[FakeOutcome]) -> dict:  # type: ignore[type-arg]
    """local T0/T1, codex T2, google T2, claude T3; `scripts` keys like local1, codex2."""
    adapters = {}
    for agent, tier in [("local", 0), ("local", 1), ("codex", 2), ("google", 2), ("claude", 3)]:
        adapters[(agent, tier)] = fake(tmp_path, agent, tier, *scripts.get(f"{agent}{tier}", []))  # type: ignore[arg-type]
    return adapters


def test_tier_zero_is_a_local_answer_without_a_worktree(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 0))
    record = h.run(readonly=True)
    assert record.status is TaskStatus.PASSED
    assert [a.role for a in record.attempts] == ["tier0"]
    assert not h.workspaces.prepared
    assert not h.verifier.calls
    call = adapters[("local", 0)].calls[0]
    assert call.readonly is True
    assert call.cwd == h.repo


def test_tier_one_is_a_distinct_local_worker(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run()
    assert [a.role for a in record.attempts] == ["worker"]
    assert adapters[("local", 0)].calls == []
    assert len(adapters[("local", 1)].calls) == 1


def test_tier_two_cloud_success(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("codex", 2))
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.attempts[0].decision.agent == "codex"


def test_tier_three_cloud_success(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("claude", 3))
    assert h.run().status is TaskStatus.PASSED


def test_successful_write_is_verified_with_the_approved_command(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    record = h.run()
    cwd, command, timeout = h.verifier.calls[0]
    assert (cwd, command) == (h.repo, "pytest -q")
    assert timeout > 0
    assert record.attempts[0].verification is not None


def test_write_success_without_an_approved_command_fails_closed(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    record = h.run(approved_verify=None)
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("verification_not_approved")
    assert not h.verifier.calls
    assert record.escalations == 0


def test_config_verify_command_is_never_used_as_approval(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1), config=Config(verify="make"))
    record = h.run(approved_verify=None)
    assert (record.stop_reason or "").startswith("verification_not_approved")


def test_readonly_task_never_runs_verification(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    record = h.run(readonly=True)
    assert record.status is TaskStatus.PASSED
    assert not h.verifier.calls


def test_readonly_is_sticky_across_escalation(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.run(readonly=True)
    assert adapters[("local", 1)].calls[0].readonly is True
    assert adapters[("codex", 2)].calls[0].readonly is True


def test_readonly_run_reporting_changed_files_is_a_failure(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("local", 1)] = fake(tmp_path, "local", 1, FakeOutcome(files_changed=["a.py"]))
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run(readonly=True)
    assert record.attempts[0].result.error_kind == "tool_denied"
    assert record.escalations == 1


@pytest.mark.parametrize("status", [None, "partial"])
def test_ok_without_done_status_is_not_completion(tmp_path: Path, status: str | None) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(worker_status=status)])  # type: ignore[arg-type]
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run()
    first = record.attempts[0].result
    assert (first.ok, first.worker_status) == (True, status)
    assert record.escalations == 1
    assert record.attempts[1].decision.agent == "codex"


def test_worktree_is_prepared_once_and_reused_across_attempts(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.run()
    assert len(h.workspaces.prepared) == 1
    assert adapters[("local", 1)].calls[0].cwd == adapters[("codex", 2)].calls[0].cwd


def test_escalation_to_the_second_tier_succeeds(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail", summary="did not work")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 1
    assert [a.decision.agent for a in record.attempts] == ["local", "codex"]
    assert "escalation 1/2" in record.attempts[1].decision.reasons[0]


def test_verification_failure_escalates_with_notes_by_reference(tmp_path: Path) -> None:
    verifier = FakeVerifier(tmp_path, [verify_failed(tmp_path)])
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1), verifier=verifier)
    record = h.run()
    assert record.status is TaskStatus.PASSED
    spec_text = (h.repo / ".agentstack" / "notes" / "t1.md").read_text(encoding="utf-8")
    assert "summarized failure" in spec_text
    assert record.attempts[0].verification is not None
    assert record.attempts[0].verification.passed is False


def test_next_provider_is_pointed_at_notes_not_a_transcript(tmp_path: Path) -> None:
    verifier = FakeVerifier(tmp_path, [verify_failed(tmp_path, "RAW-TAIL-LINE")])
    spy = Spy(fake(tmp_path, "codex", 2))
    adapters = ladder(tmp_path)
    adapters[("codex", 2)] = spy
    h = build(tmp_path, adapters, decision_for("local", 1), verifier=verifier)
    h.run()
    sent = spy.specs[0]
    assert sent.brief_path == h.repo / ".agentstack" / "notes" / "t1.md"
    assert str(sent.brief_path) in sent.text
    assert "RAW-TAIL-LINE" not in sent.text
    assert "RAW-TAIL-LINE" not in sent.brief_path.read_text(encoding="utf-8")
    assert "RAW-TAIL-LINE" in h.summaries[0][0]


def test_first_attempt_gets_no_notes(tmp_path: Path) -> None:
    spy = Spy(fake(tmp_path, "local", 1))
    adapters = ladder(tmp_path)
    adapters[("local", 1)] = spy
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.run()
    assert spy.specs[0].brief_path is None
    assert spy.specs[0].text == "fix the bug"


def test_escalations_are_bounded_by_the_configured_maximum(tmp_path: Path) -> None:
    fail = [FakeOutcome(kind="fail")]
    adapters = ladder(tmp_path, local1=fail, codex2=fail, claude3=fail)
    config = Config(routing=Routing(max_escalations=1))
    h = build(tmp_path, adapters, decision_for("local", 1), config=config)
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("max_escalations")
    assert adapters[("claude", 3)].calls == []
    assert record.escalations == 1


def test_highest_tier_failure_stops_without_retrying(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, claude3=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("claude", 3))
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert len(adapters[("claude", 3)].calls) == 1
    assert (record.stop_reason or "").startswith("no_eligible_agent")


def test_rate_limit_tries_the_lateral_provider_without_escalating(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome(kind="rate_limit")])
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 0
    assert [a.decision.agent for a in record.attempts] == ["codex", "google"]
    assert "lateral fallback" in record.attempts[1].decision.reasons[0]


def test_provider_error_with_no_lateral_left_escalates(tmp_path: Path) -> None:
    rate = [FakeOutcome(kind="rate_limit")]
    adapters = ladder(tmp_path, codex2=rate, google2=rate)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 1
    assert [a.decision.agent for a in record.attempts] == ["codex", "google", "claude"]


def test_tool_denied_is_a_worker_failure_not_a_provider_error(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome(kind="tool_denied")])
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    assert [a.decision.agent for a in record.attempts] == ["codex", "claude"]
    assert record.escalations == 1


def test_a_visited_choice_is_never_tried_twice(tmp_path: Path) -> None:
    rate = [FakeOutcome(kind="rate_limit")] * 3
    adapters = ladder(tmp_path, codex2=rate, google2=rate, claude3=rate)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    keys = [(a.decision.agent, a.decision.tier) for a in record.attempts]
    assert len(keys) == len(set(keys))
    assert record.status is TaskStatus.FAILED


def test_unavailable_routed_tier_uses_the_agents_nearest_adapter(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    del adapters[("local", 0)]
    h = build(tmp_path, adapters, decision_for("local", 0))
    record = h.run()
    assert record.attempts[0].role == "worker"
    assert record.attempts[0].decision.tier == 1


def test_attempt_numbers_increase_across_attempts(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run()
    assert [a.n for a in record.attempts] == [1, 2]
    assert [t.n for t in h.budget.tickets] == [1, 2]
