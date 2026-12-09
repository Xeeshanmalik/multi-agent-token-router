"""Failure summaries and notes, session resume isolation, choice ordering and fingerprints."""

from pathlib import Path

import pytest
from test_m3_orchestration_support import build, decision_for, fake, git, init_repo

from agentstack.adapters.fake import FakeOutcome
from agentstack.config import Routing
from agentstack.contracts import AgentName, AgentResult, TaskRecord
from agentstack.director import orchestration_choices as choices
from agentstack.director.orchestration_fingerprint import FingerprintError, tree_fingerprint
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestration_types import Clock
from agentstack.director.task_notes import TaskNotes, summarize_failure


def clock(now: float = 0.0, deadline: float = 100.0) -> Clock:
    from datetime import UTC, datetime

    return Clock(lambda: now, lambda: datetime(2026, 1, 1, tzinfo=UTC), deadline)


# --- failure summaries ---------------------------------------------------------------------


def test_summarizer_gets_at_most_the_last_200_lines_and_the_token_budget() -> None:
    seen: list[tuple[str, int, float | None]] = []

    def summarize(text: str, tokens: int, deadline: float | None) -> str:
        seen.append((text, tokens, deadline))
        return "short"

    tail = "\n".join(f"line {i}" for i in range(500))
    assert summarize_failure(tail, summarize, clock(deadline=77.0)) == "short"
    text, tokens, deadline = seen[0]
    assert (tokens, deadline) == (300, 77.0)
    assert text.splitlines()[0] == "line 300"
    assert len(text.splitlines()) == 200


def test_summary_is_bounded_even_if_the_summarizer_is_not() -> None:
    result = summarize_failure("x\ny", lambda t, n, d: "word " * 5000, clock())
    assert len(result) <= 1200


def test_summarizer_failure_uses_a_bounded_deterministic_fallback() -> None:
    def broken(text: str, tokens: int, deadline: float | None) -> str:
        raise RuntimeError("local model down")

    tail = "\n".join(f"error number {i}" for i in range(400))
    first = summarize_failure(tail, broken, clock())
    assert first == summarize_failure(tail, broken, clock())
    assert 0 < len(first) <= 1200
    assert first.splitlines()[-1] == "error number 399"


def test_empty_summarizer_output_uses_the_fallback() -> None:
    assert summarize_failure("boom", lambda t, n, d: "  ", clock()) == "boom"


def test_expired_deadline_skips_the_summarizer() -> None:
    calls: list[str] = []

    def summarize(text: str, tokens: int, deadline: float | None) -> str:
        calls.append(text)
        return "never"

    assert summarize_failure("boom", summarize, clock(now=200.0)) == "boom"
    assert calls == []


def test_blank_tail_is_not_summarized() -> None:
    def summarize(text: str, tokens: int, deadline: float | None) -> str:
        raise AssertionError("must not be called")

    assert summarize_failure("\n  \n", summarize, clock()) == ""


# --- notes -----------------------------------------------------------------------------------


def test_notes_hold_goal_results_and_last_failure(tmp_path: Path) -> None:
    notes = TaskNotes(tmp_path / "n", "t1", "fix   the\nbug")
    notes.add_result("#1 local tier 1 worker: failed")
    notes.set_failure("assertion error")
    path = notes.write()
    text = path.read_text(encoding="utf-8")
    assert path == tmp_path / "n" / "t1.md"
    assert "fix the bug" in text
    assert "#1 local tier 1 worker: failed" in text
    assert "assertion error" in text
    assert notes.has_failure


def test_notes_stay_small(tmp_path: Path) -> None:
    notes = TaskNotes(tmp_path, "t1", "g" * 5000)
    for i in range(50):
        notes.add_result(f"attempt {i} " + "word " * 200)
    text = notes.render()
    assert text.count("\n- ") <= 12
    assert len(text) < 5000


def test_notes_write_replaces_atomically_without_leftovers(tmp_path: Path) -> None:
    notes = TaskNotes(tmp_path, "t1", "goal")
    notes.write()
    notes.set_failure("second")
    notes.write()
    assert [p.name for p in tmp_path.iterdir()] == ["t1.md"]
    assert "second" in (tmp_path / "t1.md").read_text(encoding="utf-8")


# --- resume isolation --------------------------------------------------------------------------


def two_codex_tiers(tmp_path: Path, first: FakeOutcome) -> dict[tuple[AgentName, int], object]:
    return {
        ("codex", 2): fake(tmp_path, "codex", 2, first),
        ("codex", 3): fake(tmp_path, "codex", 3),
    }


def test_same_provider_role_and_workspace_resumes_the_session(tmp_path: Path) -> None:
    adapters = two_codex_tiers(tmp_path, FakeOutcome(kind="fail", session_id="S1"))
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.run()
    assert adapters[("codex", 3)].calls[0].resume == "S1"  # type: ignore[attr-defined]


def test_a_different_provider_never_resumes_another_providers_session(tmp_path: Path) -> None:
    adapters = {
        ("codex", 2): fake(tmp_path, "codex", 2, FakeOutcome(kind="fail", session_id="S1")),
        ("claude", 3): fake(tmp_path, "claude", 3),
    }
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.run()
    assert adapters[("claude", 3)].calls[0].resume is None


def test_a_review_never_resumes_a_worker_session(tmp_path: Path) -> None:
    adapters = {
        ("codex", 2): fake(tmp_path, "codex", 2, FakeOutcome(session_id="WORKER")),
        ("google", 2): fake(tmp_path, "google", 2),
    }
    h = build(tmp_path, adapters, decision_for("codex", 2, risk="high"))
    h.run()
    assert adapters[("google", 2)].calls[0].resume is None


def test_a_session_from_a_failed_call_is_not_kept(tmp_path: Path) -> None:
    adapters = two_codex_tiers(tmp_path, FakeOutcome(kind="rate_limit", session_id="S1"))
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.run()
    assert adapters[("codex", 3)].calls[0].resume is None  # type: ignore[attr-defined]


def make_state(tmp_path: Path) -> RunState:
    from datetime import UTC, datetime

    from test_m3_orchestration_support import FakeTasks, FakeTelemetry

    from agentstack.contracts import RoutingContext, RunOptions, TaskSpec

    now = datetime(2026, 1, 1, tzinfo=UTC)
    record = TaskRecord(
        id="t1", repo_root=tmp_path, created_at=now, updated_at=now, text_hash="h", max_usd=1
    )
    return RunState(
        task=TaskSpec(id="t1", text="x"),
        context=RoutingContext(repo_root=tmp_path),
        options=RunOptions(),
        cap=1.0,
        clock=clock(),
        record=record,
        tasks=FakeTasks(),
        telemetry=FakeTelemetry(),
    )


def result(session: str | None, error: str = "none") -> AgentResult:
    return AgentResult.model_validate(
        {
            "ok": error == "none",
            "summary": "s",
            "files_changed": [],
            "followups": [],
            "session_id": session,
            "tokens_in": None,
            "tokens_out": None,
            "cost_usd": 0.0,
            "duration_s": 0.0,
            "raw_path": "/dev/null",
            "error_kind": error,
        }
    )


def test_sessions_are_keyed_by_provider_role_and_workspace(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    state.remember_session("codex", "worker", result("S1"))
    assert state.resume_for("codex", "worker") == "S1"
    assert state.resume_for("codex", "review") is None
    assert state.resume_for("claude", "worker") is None
    other = tmp_path / "other"
    other.mkdir()
    state.context = state.context.model_copy(update={"repo_root": other})
    assert state.resume_for("codex", "worker") is None


def test_sessions_with_errors_or_no_id_are_not_remembered(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    state.remember_session("codex", "worker", result("S1", "crash"))
    state.remember_session("codex", "worker", result(None))
    assert state.resume_for("codex", "worker") is None


# --- choice ordering -----------------------------------------------------------------------------

LADDER: list[AgentName] = ["local", "codex", "claude"]
LATERAL: dict[AgentName, AgentName] = Routing().lateral


def test_first_choice_prefers_the_exact_key_then_the_agents_nearest_tier() -> None:
    decision = decision_for("local", 0)
    assert choices.first_choice(decision, [("local", 0), ("local", 1)]) == ("local", 0)
    assert choices.first_choice(decision, [("local", 1), ("local", 3)]) == ("local", 1)
    assert choices.first_choice(decision, [("codex", 2)]) is None


def test_lateral_prefers_the_configured_agent_then_the_same_tier() -> None:
    usable = [("google", 2), ("claude", 3), ("local", 1)]
    assert choices.lateral(("codex", 2), usable, LATERAL, 0) == ("google", 2)
    assert choices.lateral(("codex", 2), [("claude", 3), ("local", 1)], LATERAL, 0) is None


def test_lateral_never_drops_below_the_policy_floor() -> None:
    assert choices.lateral(("codex", 2), [("google", 2)], LATERAL, 3) is None


def test_escalation_takes_the_nearest_higher_tier_with_the_ladder_agent_first() -> None:
    usable = [("google", 2), ("codex", 2), ("claude", 3)]
    assert choices.escalate(1, usable, LADDER) == ("codex", 2)
    assert choices.escalate(2, usable, LADDER) == ("claude", 3)
    assert choices.escalate(3, usable, LADDER) is None


def test_escalation_skips_a_tier_with_nothing_usable() -> None:
    assert choices.escalate(1, [("claude", 3)], LADDER) == ("claude", 3)


def test_reviewer_is_a_different_provider_configured_lateral_first() -> None:
    usable = [("codex", 2), ("google", 2), ("claude", 3), ("local", 1)]
    assert choices.reviewer("codex", usable, LATERAL) == ("google", 2)
    assert choices.reviewer("google", usable, LATERAL) == ("codex", 2)
    assert choices.reviewer("google", [("claude", 3), ("local", 1)], LATERAL) == ("claude", 3)
    assert choices.reviewer("codex", [("codex", 2)], LATERAL) is None
    assert choices.reviewer("codex", [("local", 0)], LATERAL) is None


# --- fingerprints ---------------------------------------------------------------------------------


def test_fingerprint_is_stable_for_an_unchanged_tree(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "r")
    assert tree_fingerprint(repo, timeout_s=10) == tree_fingerprint(repo, timeout_s=10)


@pytest.mark.parametrize("change", ["new", "edit", "delete", "commit"])
def test_fingerprint_changes_when_files_change(tmp_path: Path, change: str) -> None:
    repo = init_repo(tmp_path / "r")
    before = tree_fingerprint(repo, timeout_s=10)
    if change == "new":
        (repo / "new.txt").write_text("x", encoding="utf-8")
    elif change == "edit":
        (repo / "README.md").write_text("changed\n", encoding="utf-8")
    elif change == "delete":
        (repo / "README.md").unlink()
    else:
        (repo / "README.md").write_text("changed\n", encoding="utf-8")
        git(repo, "commit", "-qam", "reviewer commit")
    assert tree_fingerprint(repo, timeout_s=10) != before


def test_fingerprint_detects_a_second_edit_to_an_already_changed_file(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "r")
    (repo / "README.md").write_text("one\n", encoding="utf-8")
    before = tree_fingerprint(repo, timeout_s=10)
    (repo / "README.md").write_text("two\n", encoding="utf-8")
    assert tree_fingerprint(repo, timeout_s=10) != before


def test_fingerprint_fails_closed_outside_a_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(FingerprintError):
        tree_fingerprint(plain, timeout_s=10)
