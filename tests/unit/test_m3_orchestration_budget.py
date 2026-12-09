"""Privacy, budget reservation/settlement, cost, deadline and cancellation behavior."""

from pathlib import Path

import pytest
from test_m3_orchestration_support import (
    FakeRouter,
    FakeVerifier,
    Harness,
    Spy,
    build,
    decision_for,
    fake,
    verify_failed,
)

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.contracts import AgentName, AgentResult, TaskSpec, TaskStatus


def ladder(
    tmp_path: Path, **scripts: list[FakeOutcome]
) -> dict[tuple[AgentName, int], FakeAdapter]:
    spec: list[tuple[AgentName, int]] = [
        ("local", 1),
        ("codex", 2),
        ("google", 2),
        ("claude", 3),
    ]
    return {(a, t): fake(tmp_path, a, t, *scripts.get(f"{a}{t}", [])) for a, t in spec}


def local_only(task: TaskSpec, eligible: list[AgentName], n: int) -> list[AgentName]:
    return [a for a in eligible if a == "local"]


class Advancing:
    """An adapter that moves the injected clock while it runs, then delegates."""

    def __init__(self, inner: FakeAdapter, h: list[Harness], seconds: float) -> None:
        self.inner, self._h, self._seconds = inner, h, seconds
        self.name, self.tier = inner.name, inner.tier

    def available(self) -> bool:
        return True

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        self._h[0].clock.t += self._seconds
        return self.inner.run(task, cwd, readonly, resume)


class Raising:
    """An adapter whose run raises."""

    def __init__(self, name: AgentName, tier: int, error: BaseException) -> None:
        self.name, self.tier, self._error = name, tier, error

    def available(self) -> bool:
        return True

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        raise self._error


# --- privacy -----------------------------------------------------------------------------


def test_local_failure_under_a_privacy_lock_makes_no_cloud_call(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    router = FakeRouter(decision_for("local", 1), allow=local_only)
    h = build(tmp_path, adapters, decision_for("local", 1), router=router)
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("privacy_locked")
    assert all(not adapters[k].calls for k in adapters if k[0] != "local")
    assert {t.agent for t in h.budget.tickets} == {"local"}


def test_a_refused_agent_stays_refused_even_if_the_guard_later_allows_it(tmp_path: Path) -> None:
    def deny_then_allow(task: TaskSpec, eligible: list[AgentName], n: int) -> list[AgentName]:
        return [a for a in eligible if a != "codex"] if n == 1 else list(eligible)

    adapters = ladder(
        tmp_path, local1=[FakeOutcome(kind="fail")], google2=[FakeOutcome(kind="fail")]
    )
    router = FakeRouter(decision_for("local", 1), allow=deny_then_allow)
    h = build(tmp_path, adapters, decision_for("local", 1), router=router)
    h.run()
    assert adapters[("codex", 2)].calls == []
    assert all("codex" not in e for e in h.router.guard_eligible[2:])


def test_guard_sees_the_notes_and_changed_paths_before_each_attempt(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail", files={"a.py": "x"})])
    verifier = FakeVerifier(tmp_path, [verify_failed(tmp_path)])
    h = build(tmp_path, adapters, decision_for("local", 1), verifier=verifier)
    h.run()
    assert "summarized failure" in h.router.guard_tasks[-1].text
    assert "a.py" in h.router.guard_contexts[-1].paths


def test_guard_runs_again_before_every_attempt(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.run()
    assert len(h.router.guard_tasks) >= 2


# --- budget --------------------------------------------------------------------------------


def test_reserve_denial_falls_back_to_the_lateral_provider(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.budget.deny_reserve.add("codex")
    record = h.run()
    assert record.status is TaskStatus.PASSED
    assert adapters[("codex", 2)].calls == []
    assert [t.agent for t in h.budget.tickets] == ["google"]


def test_budget_exhaustion_stops_with_a_clear_reason_and_no_dispatch(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.budget.deny_reserve.update({"codex", "google", "claude"})
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("budget_exhausted")
    assert all(not a.calls for a in adapters.values())


def test_every_call_is_reserved_before_and_settled_after(tmp_path: Path) -> None:
    class Order:
        name: AgentName = "local"
        tier = 1

        def __init__(self, h: list[Harness]) -> None:
            self._h = h

        def available(self) -> bool:
            return True

        def run(self, t: TaskSpec, c: Path, r: bool, s: str | None) -> AgentResult:
            budget = self._h[0].budget
            assert len(budget.tickets) == len(budget.settlements) + 1
            return fake(tmp_path, "local", 1).run(t, c, r, s)

    holder: list[Harness] = []
    h = build(tmp_path, {("local", 1): Order(holder)}, decision_for("local", 1))
    holder.append(h)
    h.run()
    assert len(h.budget.tickets) == len(h.budget.settlements) == 1


def test_settlement_reports_started_calls_with_their_result(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("codex", 2))
    record = h.run()
    ticket, result, started = h.budget.settlements[0]
    assert started is True
    assert result == record.attempts[0].result
    assert ticket.agent == "codex"
    assert ticket.reserved_usd == 0.5


def test_local_calls_reserve_zero_usd(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    h.run()
    assert h.budget.tickets[0].reserved_usd == 0.0


def test_unknown_cloud_cost_is_flagged_and_not_counted_as_zero(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome(cost_usd=None)])
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    assert record.has_unknown_cost is True
    assert record.known_cost_usd == 0


def test_local_call_without_a_cost_is_not_unknown(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(cost_usd=None)])
    h = build(tmp_path, adapters, decision_for("local", 1))
    assert h.run().has_unknown_cost is False


def test_known_costs_accumulate_across_attempts(tmp_path: Path) -> None:
    adapters = ladder(
        tmp_path,
        local1=[FakeOutcome(kind="fail", cost_usd=0.0)],
        codex2=[FakeOutcome(cost_usd=0.2)],
    )
    h = build(tmp_path, adapters, decision_for("local", 1))
    assert h.run().known_cost_usd == pytest.approx(0.2)


def test_paid_call_above_the_threshold_asks_for_consent(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("codex", 2))
    h.run(approved_cloud_caps={"codex": 2.0, "google": 2.0, "claude": 2.0})
    assert h.confirmations == [("codex", 2.0)]


def test_paid_call_below_the_threshold_does_not_ask(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("codex", 2))
    h.run()
    assert h.confirmations == []


def test_declined_consent_makes_no_paid_reservation_or_call(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("codex", 2), confirm=False)
    record = h.run(approved_cloud_caps={"codex": 2.0, "google": 2.0, "claude": 2.0})
    assert record.status is TaskStatus.FAILED
    assert not h.budget.tickets
    assert all(not a.calls for a in adapters.values())
    assert "declined" in (record.stop_reason or "")


def test_local_work_never_asks_for_consent(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    h.run()
    assert h.confirmations == []


def test_an_adapter_exception_is_a_crash_settled_as_unknown_cost(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("codex", 2)] = Raising("codex", 2, ValueError("boom"))  # type: ignore[assignment]
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run()
    assert record.attempts[0].result.error_kind == "crash"
    assert "ValueError" in record.attempts[0].result.summary
    assert "boom" not in record.attempts[0].result.summary
    _, result, started = h.budget.settlements[0]
    assert (result, started) == (None, True)
    assert record.has_unknown_cost is True
    assert record.attempts[1].decision.agent == "google"


# --- deadline -----------------------------------------------------------------------------


def test_adapter_task_gets_only_the_remaining_timeout(tmp_path: Path) -> None:
    spy = Spy(fake(tmp_path, "local", 1))
    h = build(tmp_path, {("local", 1): spy}, decision_for("local", 1))
    h.director.run(h.task(timeout_s=100), h.context(deadline=1050.0), h.options())
    assert spy.specs[0].timeout_s == 50.0


def test_verification_gets_only_the_remaining_time(tmp_path: Path) -> None:
    holder: list[Harness] = []
    adapters = {("local", 1): Advancing(fake(tmp_path, "local", 1), holder, 30.0)}
    h = build(tmp_path, adapters, decision_for("local", 1))  # type: ignore[arg-type]
    holder.append(h)
    h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert h.verifier.calls[0][2] == pytest.approx(70.0)


def test_no_call_is_reserved_after_the_deadline(tmp_path: Path) -> None:
    holder: list[Harness] = []
    inner = fake(tmp_path, "local", 1, FakeOutcome(kind="fail"))
    adapters = {
        ("local", 1): Advancing(inner, holder, 200.0),
        ("codex", 2): fake(tmp_path, "codex", 2),
    }
    h = build(tmp_path, adapters, decision_for("local", 1))  # type: ignore[arg-type]
    holder.append(h)
    record = h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert len(h.budget.tickets) == 1
    assert adapters[("codex", 2)].calls == []  # type: ignore[attr-defined]


def test_no_verification_starts_after_the_deadline(tmp_path: Path) -> None:
    holder: list[Harness] = []
    adapters = {("local", 1): Advancing(fake(tmp_path, "local", 1), holder, 500.0)}
    h = build(tmp_path, adapters, decision_for("local", 1))  # type: ignore[arg-type]
    holder.append(h)
    record = h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert not h.verifier.calls


def test_an_expired_deadline_stops_before_routing(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    record = h.director.run(h.task(), h.context(deadline=999.0), h.options())
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert not h.router.route_calls
    assert not h.budget.tickets


def test_the_summarizer_gets_the_task_deadline(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    verifier = FakeVerifier(tmp_path, [verify_failed(tmp_path)])
    h = build(tmp_path, adapters, decision_for("local", 1), verifier=verifier)
    h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert h.summaries[0][1:] == (300, 1100.0)


# --- cancellation and failure ----------------------------------------------------------------


def test_cancellation_is_persisted_settled_and_reraised(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    adapters[("local", 1)] = Raising("local", 1, KeyboardInterrupt())  # type: ignore[assignment]
    h = build(tmp_path, adapters, decision_for("local", 1))
    with pytest.raises(KeyboardInterrupt):
        h.run()
    record = h.tasks.get("t1")
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("cancelled")
    assert record.escalations == 0
    assert adapters[("codex", 2)].calls == []
    assert h.budget.settlements[0][1:] == (None, True)
    assert h.telemetry.finished[-1].stop_reason == record.stop_reason


def test_an_unexpected_error_is_recorded_as_a_terminal_state(tmp_path: Path) -> None:
    class Broken(FakeVerifier):
        def run(self, cwd: Path, approved_command: str, timeout_s: float):  # type: ignore[no-untyped-def]
            raise ValueError("verifier bug")

    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1), verifier=Broken(tmp_path))
    with pytest.raises(ValueError, match="verifier bug"):
        h.run()
    assert h.tasks.get("t1").stop_reason == "internal_error: ValueError"


def test_workspace_failure_stops_before_any_call(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1))

    def refuse(repo: Path, task_id: str, readonly: bool) -> None:
        raise OSError("no space")

    h.workspaces.prepare = refuse  # type: ignore[method-assign,assignment]
    record = h.run()
    assert record.stop_reason == "workspace_unavailable: OSError"
    assert not h.budget.tickets


def test_a_writable_worktree_for_a_readonly_task_is_refused(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.workspaces.writable_for_readonly = True
    record = h.run(readonly=True)
    assert (record.stop_reason or "").startswith("workspace_unavailable")
    assert not adapters[("local", 1)].calls


# --- records ---------------------------------------------------------------------------------


def test_every_decision_attempt_and_terminal_state_is_recorded(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    record = h.run()
    assert [d.agent for d in h.telemetry.decisions] == ["local", "codex"]
    assert {a.n for a in h.telemetry.attempts} == {1, 2}
    assert h.telemetry.begun[0][1].id == "t1"
    assert h.telemetry.finished == [record]
    assert h.tasks.get("t1") == record


def test_status_transitions_are_persisted_in_order(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(kind="fail")])
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.run()
    seen = [r.status for r in h.tasks.puts]
    ordered = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
    assert ordered[:2] == [TaskStatus.QUEUED, TaskStatus.ROUTING]
    assert TaskStatus.ESCALATED in ordered
    assert ordered[-1] is TaskStatus.PASSED


def test_the_record_holds_neither_task_text_nor_transcripts(tmp_path: Path) -> None:
    h = build(tmp_path, ladder(tmp_path), decision_for("local", 1))
    record = h.run("TASK-TEXT-MARKER fix it")
    assert "TASK-TEXT-MARKER" not in record.model_dump_json()
    assert len(record.text_hash) == 64


def test_time_spent_preparing_the_worktree_blocks_the_reservation(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1))
    real_prepare = h.workspaces.prepare

    def slow_prepare(repo: Path, task_id: str, readonly: bool):  # type: ignore[no-untyped-def]
        h.clock.t += 500.0
        return real_prepare(repo, task_id, readonly)

    h.workspaces.prepare = slow_prepare  # type: ignore[method-assign]
    record = h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert not h.budget.tickets
    assert not adapters[("local", 1)].calls


def test_a_reservation_that_outlives_the_deadline_is_settled_as_never_started(
    tmp_path: Path,
) -> None:
    adapters = ladder(tmp_path)
    h = build(tmp_path, adapters, decision_for("local", 1))
    real_reserve = h.budget.reserve

    def slow_reserve(*args, **kwargs):  # type: ignore[no-untyped-def]
        ticket = real_reserve(*args, **kwargs)
        h.clock.t += 500.0
        return ticket

    h.budget.reserve = slow_reserve  # type: ignore[method-assign]
    record = h.director.run(h.task(timeout_s=100), h.context(), h.options())
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert [(r, s) for _, r, s in h.budget.settlements] == [(None, False)]
    assert not adapters[("local", 1)].calls
    assert not record.attempts
