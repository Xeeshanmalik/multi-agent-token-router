"""plan/dry-run, eligibility intersection and the fan-out stop: no side effects, no dispatch."""

from pathlib import Path

import pytest
from test_m3_orchestration_support import (
    FakeRouter,
    Harness,
    build,
    decision_for,
    fake,
)

from agentstack.adapters.fake import FakeAdapter
from agentstack.contracts import AgentName, RouteUnavailableError, TaskStatus


def two_tier(tmp_path: Path) -> dict[tuple[AgentName, int], FakeAdapter]:
    return {
        ("local", 1): fake(tmp_path, "local", 1),
        ("codex", 2): fake(tmp_path, "codex", 2),
    }


def side_effects(h: Harness) -> list[object]:
    """Everything a plan must leave empty."""
    return [
        h.tasks.puts,
        h.budget.tickets,
        h.budget.settlements,
        h.workspaces.prepared,
        h.verifier.calls,
        h.telemetry.begun,
        h.telemetry.decisions,
        h.telemetry.attempts,
        h.telemetry.finished,
        h.confirmations,
        h.summaries,
    ]


def test_plan_returns_the_routed_decision(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    decision = h.director.plan(h.task(), h.context(), h.options())
    assert (decision.agent, decision.tier) == ("local", 1)


def test_plan_has_no_side_effects_and_calls_no_adapter(tmp_path: Path) -> None:
    adapters = two_tier(tmp_path)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    h.director.plan(h.task(), h.context(), h.options())
    assert all(not effect for effect in side_effects(h))
    assert all(not a.calls for a in adapters.values())
    assert not (h.repo / ".agentstack").exists()


def test_dry_run_returns_a_transient_record_without_side_effects(tmp_path: Path) -> None:
    adapters = two_tier(tmp_path)
    h = build(tmp_path, adapters, decision_for("codex", 2))
    record = h.run(dry_run=True)
    assert record.decision is not None
    assert record.stop_reason == "dry_run"
    assert all(not effect for effect in side_effects(h))
    assert all(not a.calls for a in adapters.values())


def test_plan_gives_the_router_the_category_history_window(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    h.director.plan(h.task(), h.context(), h.options())
    assert h.telemetry.history_calls == [(None, 20)]
    assert h.router.histories == [[]]


def test_plan_gives_the_router_only_eligible_agents(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    h.budget.blocked.add("codex")
    h.director.plan(h.task(), h.context(), h.options())
    assert h.router.route_calls[0][2] == ["local"]


def test_cloud_agent_without_an_approved_estimate_is_ineligible(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    h.director.plan(h.task(), h.context(), h.options(approved_cloud_caps={}))
    assert h.router.route_calls[0][2] == ["local"]
    assert h.budget.previews[0]["codex"] is None
    assert h.budget.previews[0]["local"] == 0.0


def test_unavailable_adapter_is_not_eligible(tmp_path: Path) -> None:
    adapters = two_tier(tmp_path)
    adapters[("codex", 2)] = fake(tmp_path, "codex", 2, available=False)
    h = build(tmp_path, adapters, decision_for("local", 1))
    h.director.plan(h.task(), h.context(), h.options())
    assert h.router.route_calls[0][2] == ["local"]


def test_guard_narrowing_reaches_the_router(tmp_path: Path) -> None:
    router = FakeRouter(decision_for("local", 1), allow=lambda t, e, n: ["local"])
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1), router=router)
    h.director.plan(h.task(), h.context(), h.options())
    assert h.router.route_calls[0][2] == ["local"]


def test_plan_raises_when_budget_blocks_every_agent(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    h.budget.blocked.update({"local", "codex"})
    with pytest.raises(RouteUnavailableError, match="budget_exhausted"):
        h.director.plan(h.task(), h.context(), h.options())


def test_plan_propagates_the_routers_unavailable_error(tmp_path: Path) -> None:
    router = FakeRouter(decision_for(), route_error=RouteUnavailableError("nothing fits"))
    h = build(tmp_path, two_tier(tmp_path), decision_for(), router=router)
    with pytest.raises(RouteUnavailableError, match="nothing fits"):
        h.director.plan(h.task(), h.context(), h.options())


def test_router_choice_outside_the_eligible_set_is_refused(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("codex", 2))
    h.budget.blocked.add("codex")
    with pytest.raises(RouteUnavailableError, match="not eligible"):
        h.director.plan(h.task(), h.context(), h.options())


def test_policy_minimum_tier_raises_a_lower_routed_tier(tmp_path: Path) -> None:
    router = FakeRouter(decision_for("codex", 1), min_tier=2)
    h = build(tmp_path, two_tier(tmp_path), decision_for("codex", 1), router=router)
    assert h.director.plan(h.task(), h.context(), h.options()).tier == 2


def test_sticky_readonly_from_the_guard_reaches_the_router(tmp_path: Path) -> None:
    router = FakeRouter(decision_for("local", 1), readonly=True)
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1), router=router)
    h.director.plan(h.task(), h.context(), h.options())
    assert h.router.route_calls[0][1].readonly is True


def test_router_gets_the_earlier_of_context_and_task_deadlines(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    task = h.task(timeout_s=100)
    h.director.plan(task, h.context(deadline=1050.0), h.options())
    assert h.router.route_calls[0][0].deadline == 1050.0
    h.director.plan(task, h.context(deadline=5000.0), h.options())
    assert h.router.route_calls[1][0].deadline == 1100.0


def test_effective_cap_is_the_minimum_of_config_task_and_run(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    record = h.run(task_kwargs={"max_usd": 2.0}, max_usd=0.25)
    assert record.max_usd == 0.25
    assert h.run(task_kwargs={"max_usd": 2.0}).max_usd == 2.0
    assert h.run().max_usd == 3.0


def test_zero_run_cap_is_allowed_and_blocks_no_local_work(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    record = h.run(max_usd=0.0)
    assert record.max_usd == 0.0
    assert record.status is TaskStatus.PASSED


def test_complexity_five_stops_for_fanout_without_dispatch(tmp_path: Path) -> None:
    adapters = two_tier(tmp_path)
    h = build(tmp_path, adapters, decision_for("claude", 3, fanout=True))
    adapters[("claude", 3)] = fake(tmp_path, "claude", 3)
    record = h.run()
    assert record.stop_reason == "fanout_requires_m7"
    assert record.status is TaskStatus.FAILED
    assert not h.budget.tickets
    assert not h.workspaces.prepared
    assert all(not a.calls for a in adapters.values())


def test_fanout_stop_is_persisted_and_finished(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1, fanout=True))
    h.run()
    assert h.tasks.get("t1").stop_reason == "fanout_requires_m7"
    assert h.telemetry.finished[-1].stop_reason == "fanout_requires_m7"


def test_route_unavailable_is_recorded_as_a_terminal_state(tmp_path: Path) -> None:
    h = build(tmp_path, two_tier(tmp_path), decision_for("local", 1))
    h.budget.blocked.update({"local", "codex"})
    record = h.run()
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("budget_exhausted")
    assert h.tasks.get("t1").status is TaskStatus.FAILED
