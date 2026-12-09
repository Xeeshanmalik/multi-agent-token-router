"""Tier mapping, bumps, the category floor and agent choice (§5.6)."""

from datetime import UTC, datetime, timedelta

import pytest

from agentstack.config import CategoryFloor, Routing
from agentstack.contracts import AgentName, CategorySample, ClassifierOutput, RouteUnavailableError
from agentstack.director import routing_tiers as tiers

ROUTING = Routing()
FLOOR = CategoryFloor(window=5, fail_rate=0.4)
T0 = datetime(2026, 12, 1, tzinfo=UTC)
ALL: list[AgentName] = ["local", "codex", "google", "claude"]


def _out(**over: object) -> ClassifierOutput:
    base = {
        "task_type": "bugfix",
        "complexity": 2,
        "est_files_touched": 1,
        "needs_design": False,
        "context_tokens": 0,
        "risk": "low",
        "multimodal": False,
        "confidence": 0.9,
        "rationale": "r",
    }
    return ClassifierOutput.model_validate({**base, **over})


def _samples(outcomes: list[bool], task_type: str = "bugfix") -> list[CategorySample]:
    """Newest first: outcomes[0] is the most recent task."""
    return [
        CategorySample(
            task_id=f"{task_type}-{i}",
            task_type=task_type,
            tier=1,
            passed=passed,
            created_at=T0 - timedelta(hours=i),
        )
        for i, passed in enumerate(outcomes)
    ]


@pytest.mark.parametrize(("complexity", "tier"), [(1, 0), (2, 1), (3, 2), (4, 3)])
def test_complexity_maps_to_tier(complexity: int, tier: int) -> None:
    assert tiers.base_tier(complexity) == tier


def test_complexity_five_maps_to_top_tier() -> None:
    assert tiers.base_tier(5) == 3


def test_high_risk_triggers_bump() -> None:
    assert tiers.bump_reasons(_out(risk="high"), sensitive_code=False) == ["risk=high"]


def test_confidence_just_below_half_triggers_bump() -> None:
    assert tiers.bump_reasons(_out(confidence=0.49), sensitive_code=False)


def test_confidence_of_exactly_half_does_not_bump() -> None:
    assert tiers.bump_reasons(_out(confidence=0.5), sensitive_code=False) == []


def test_sensitive_code_triggers_bump() -> None:
    assert tiers.bump_reasons(_out(), sensitive_code=True)


def test_combined_bump_raises_only_one_tier() -> None:
    output = _out(risk="high", confidence=0.1)
    reasons = tiers.bump_reasons(output, sensitive_code=True)
    assert tiers.target_tier(output, bumped=bool(reasons), floor_bumped=False) == 2


def test_bumps_saturate_at_tier_three() -> None:
    assert tiers.target_tier(_out(complexity=4), bumped=True, floor_bumped=True) == 3


def test_floor_adds_one_further_bump() -> None:
    assert tiers.target_tier(_out(complexity=2), bumped=True, floor_bumped=True) == 3


def test_floor_ignores_other_task_types() -> None:
    history = _samples([False] * 5, task_type="docs")
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is None


def test_floor_rate_equal_to_threshold_does_not_bump() -> None:
    history = _samples([False, False, True, True, True])
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is None


def test_floor_rate_above_threshold_bumps() -> None:
    history = _samples([False, False, False, True, True])
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is not None


def test_floor_window_keeps_only_newest_samples() -> None:
    history = _samples([True] * 5 + [False] * 10)
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is None


def test_floor_orders_by_time_not_input_order() -> None:
    history = list(reversed(_samples([True] * 5 + [False] * 10)))
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is None


def test_floor_counts_each_task_once() -> None:
    repeated = _samples([False])[0]
    history = [repeated, repeated, repeated, *_samples([True, True, True, True])[1:]]
    assert tiers.category_floor_reason("bugfix", history, FLOOR) is None


def test_floor_without_history_does_not_bump() -> None:
    assert tiers.category_floor_reason("bugfix", [], FLOOR) is None


def test_choose_agent_uses_tier_owner() -> None:
    assert tiers.choose_agent(3, ALL, ROUTING, google_first=False)[:2] == ("claude", 3)


def test_choose_agent_never_reintroduces_excluded_agent() -> None:
    agent, tier, _ = tiers.choose_agent(3, ["local", "codex"], ROUTING, google_first=False)
    assert (agent, tier) == ("codex", 2)


def test_choose_agent_falls_back_to_local_worker_not_tier0() -> None:
    assert tiers.choose_agent(3, ["local"], ROUTING, google_first=False)[:2] == ("local", 1)


def test_choose_agent_prefers_google_for_long_context() -> None:
    assert tiers.choose_agent(2, ALL, ROUTING, google_first=True)[0] == "google"


def test_choose_agent_uses_lateral_when_codex_excluded() -> None:
    allowed: list[AgentName] = ["local", "google", "claude"]
    assert tiers.choose_agent(2, allowed, ROUTING, google_first=False)[0] == "google"


def test_choose_agent_raises_when_nothing_is_allowed() -> None:
    with pytest.raises(RouteUnavailableError):
        tiers.choose_agent(2, [], ROUTING, google_first=False)
