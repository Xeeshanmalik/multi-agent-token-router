"""Deterministic qualifications, guard boundaries and exploration proposals."""

from typing import Literal

import pytest

from agentstack.config import MetaRouter as Settings
from agentstack.contracts import (
    AdaptiveCandidate,
    AgentName,
    BanditCell,
    ClassifierOutput,
    DecisionLayer,
    EvidenceKind,
    MetaRequest,
    RoutingDecision,
)
from agentstack.director.meta_math import expected_cost_per_success, posterior_mean
from agentstack.director.meta_router import MetaRouter


def _candidate(
    agent: AgentName = "claude",
    *,
    tier: int = 3,
    successes: int = 9,
    failures: int = 1,
    mean: float = 0.2,
    unknown: int = 0,
    evidence: EvidenceKind = "live",
) -> AdaptiveCandidate:
    count = successes + failures
    return AdaptiveCandidate(
        agent=agent,
        tier=tier,
        cell=BanditCell(
            agent=agent,
            task_type="bugfix",
            complexity=3,
            evidence=evidence,
            successes=successes,
            failures=failures,
            known_cost_samples=count - unknown,
            unknown_cost_samples=unknown,
            known_cost_total_usd=mean * (count - unknown),
        ),
    )


def _request(
    *candidates: AdaptiveCandidate,
    headroom: float | None = None,
    risk: Literal["low", "medium", "high"] = "low",
    layer: DecisionLayer = "classifier",
    tier: int = 2,
    fanout: bool = False,
    classified: bool = True,
    evidence: EvidenceKind = "live",
) -> MetaRequest:
    classifier = ClassifierOutput(
        task_type="bugfix",
        complexity=3,
        est_files_touched=1,
        needs_design=False,
        context_tokens=100,
        risk=risk,
        multimodal=False,
        confidence=0.9,
        rationale="small",
    )
    return MetaRequest(
        baseline=RoutingDecision(
            task_id="task",
            layer=layer,
            agent="codex",
            tier=tier,
            readonly=False,
            candidates=["codex", "google", "claude"],
            reasons=[],
            fanout=fanout,
            classifier=classifier if classified else None,
        ),
        candidates=candidates,
        budget_headroom_fraction=headroom,
        evidence=evidence,
    )


def _router(*, draw: float = 0.0, **settings: object) -> MetaRouter:
    return MetaRouter(Settings.model_validate(settings), random_value=lambda: draw)


def test_cold_start_preserves_baseline_without_eligible_prediction() -> None:
    choice = _router().choose(_request())
    assert (choice.agent, choice.tier, choice.eligible) == ("codex", 2, False)
    assert choice.predicted_success is None


def test_beta_prior_does_not_count_as_observed_samples() -> None:
    cell = BanditCell(task_type="bugfix", complexity=3, agent="codex")
    assert posterior_mean(cell) == 0.5
    assert expected_cost_per_success(cell) is None
    choice = _router().choose(_request(_candidate(successes=9, failures=0)))
    assert not choice.eligible


@pytest.mark.parametrize(
    ("samples", "threshold", "eligible"), [(10, 5 / 6, True), (9, 0.8, False), (10, 0.84, False)]
)
def test_sample_and_threshold_boundaries(samples: int, threshold: float, eligible: bool) -> None:
    candidate = _candidate(successes=samples - 1, failures=1)
    choice = _router(success_threshold=threshold).choose(_request(candidate))
    assert choice.eligible is eligible


def test_known_zero_cost_is_valid() -> None:
    choice = _router().choose(_request(_candidate(mean=0.0)))
    assert choice.eligible
    assert choice.estimated_cost_usd == 0.0
    assert choice.expected_cost_per_success_usd == 0.0


@pytest.mark.parametrize("unknown", [1, 10])
def test_partial_or_unknown_cost_cannot_win(unknown: int) -> None:
    assert not _router().choose(_request(_candidate(mean=0.0, unknown=unknown))).eligible


def test_ranking_uses_expected_cost_per_success() -> None:
    candidate = _candidate("claude", mean=0.8)
    baseline = _candidate("codex", tier=2, mean=0.79, successes=8, failures=2)
    choice = _router(success_threshold=0.7).choose(_request(baseline, candidate))
    assert choice.agent == "claude"
    assert choice.predicted_success == pytest.approx(5 / 6)
    assert choice.expected_cost_per_success_usd == pytest.approx(0.96)


def test_tie_prefers_baseline() -> None:
    choice = _router().choose(_request(_candidate(), _candidate("codex", tier=2)))
    assert choice.agent == "codex"
    assert choice.eligible


def test_tie_without_baseline_prefers_agent_name() -> None:
    choice = _router().choose(_request(_candidate("google", tier=2), _candidate()))
    assert choice.agent == "claude"


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate("local", tier=1),
        _candidate("claude", tier=1),
        _candidate(evidence="fake"),
        _candidate(evidence="unverified"),
        AdaptiveCandidate(agent="claude", tier=3),
        _candidate().model_copy(update={"cell": _candidate("google").cell}),
        _candidate().model_copy(
            update={"cell": _candidate().cell.model_copy(update={"complexity": 4})}
        ),
        _candidate().model_copy(
            update={"cell": _candidate().cell.model_copy(update={"task_type": "edit"})}
        ),
    ],
)
def test_ineligible_or_mismatched_candidate_cannot_widen_pool(candidate: AdaptiveCandidate) -> None:
    assert not _router().choose(_request(candidate)).eligible


def test_duplicate_provider_fails_closed() -> None:
    assert not _router().choose(_request(_candidate(), _candidate(tier=2))).eligible


@pytest.mark.parametrize(
    "route_request",
    [
        _request(_candidate(), layer="forced"),
        _request(_candidate(), layer="policy"),
        _request(_candidate(), tier=0),
        _request(_candidate(), fanout=True),
        _request(_candidate(), classified=False),
    ],
)
def test_bypassed_routes_preserve_baseline(route_request: MetaRequest) -> None:
    choice = _router().choose(route_request)
    assert (choice.agent, choice.tier) == (
        route_request.baseline.agent,
        route_request.baseline.tier,
    )
    assert not choice.eligible


def test_disabled_preserves_baseline() -> None:
    assert not _router(enabled=False).choose(_request(_candidate())).eligible


@pytest.mark.parametrize("shadow", [True, False])
def test_shadow_configuration_records_proposal(shadow: bool) -> None:
    choice = _router(shadow=shadow).choose(_request(_candidate()))
    assert choice.agent == "claude"
    assert choice.shadow is shadow


def _explorable(*, risk: Literal["low", "medium", "high"] = "low") -> MetaRequest:
    # More reliable, higher raw-cost winner versus a cheaper qualified alternative.
    return _request(
        _candidate("claude", successes=98, failures=0, mean=1.0),
        _candidate("google", tier=2, mean=0.9),
        headroom=0.9,
        risk=risk,
    )


@pytest.mark.parametrize(
    ("draw", "explored"), [(0.0, True), (0.049999, True), (0.05, False), (0.99, False)]
)
def test_exploration_rng_boundary(draw: float, explored: bool) -> None:
    choice = _router(draw=draw).choose(_explorable())
    assert choice.explored is explored
    assert choice.agent == ("google" if explored else "claude")


@pytest.mark.parametrize("headroom", [None, 0.0, 0.5])
def test_exploration_requires_more_than_half_known_headroom(headroom: float | None) -> None:
    request = _explorable().model_copy(update={"budget_headroom_fraction": headroom})
    assert not _router().choose(request).explored


def test_high_risk_prevents_exploration() -> None:
    assert not _router().choose(_explorable(risk="high")).explored


def test_zero_rate_does_not_call_rng() -> None:
    def fail() -> float:
        raise AssertionError("RNG must not be called")

    router = MetaRouter(Settings(explore_rate=0.0), random_value=fail)
    assert not router.choose(_explorable()).explored


def test_equal_or_higher_cost_cannot_explore() -> None:
    request = _request(_candidate("codex", tier=2), _candidate(mean=0.3), headroom=0.9)
    assert not _router().choose(request).explored


def test_exploration_compares_with_winner_instead_of_baseline() -> None:
    request = _request(
        _candidate("codex", tier=2, mean=10.0),
        _candidate(mean=0.2),
        _candidate("google", tier=2, mean=1.0),
        headroom=0.9,
    )
    choice = _router().choose(request)
    assert choice.agent == "claude"
    assert not choice.explored


@pytest.mark.parametrize("draw", [-0.1, 1.0, float("nan"), float("inf"), True])
def test_invalid_injected_rng_is_rejected(draw: float) -> None:
    with pytest.raises(ValueError, match="random_value"):
        _router(draw=draw).choose(_explorable())


def test_fake_partition_requires_explicit_fake_request() -> None:
    choice = _router().choose(_request(_candidate(evidence="fake"), evidence="fake"))
    assert choice.eligible


def test_constructor_and_choose_do_not_mutate_inputs() -> None:
    settings = Settings()
    request = _request(_candidate())
    before = request.model_dump_json()
    router = MetaRouter(settings, random_value=lambda: 0.0)
    settings.enabled = False
    assert router.choose(request).eligible
    assert request.model_dump_json() == before
