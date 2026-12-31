"""Pure adaptive proposals over the coordinator's already-guarded candidate pool."""

import math
from collections.abc import Callable

from agentstack import config
from agentstack.contracts import AdaptiveCandidate, BanditCell, MetaChoice, MetaRequest
from agentstack.director.meta_math import expected_cost_per_success, posterior_mean, qualifies


class MetaRouter:
    """Qualify observed cells, rank expected costs, and optionally explore in shadow."""

    def __init__(self, settings: config.MetaRouter, *, random_value: Callable[[], float]) -> None:
        self._settings = settings.model_copy(deep=True)
        self._random_value = random_value

    def choose(self, request: MetaRequest) -> MetaChoice:
        """Return a bounded proposal without I/O, reservations or execution authority."""
        baseline = request.baseline
        reason = self._bypass(request)
        if reason is not None:
            return self._fallback(request, reason)
        candidates = [
            candidate for candidate in request.candidates if self._eligible(request, candidate)
        ]
        # A provider cannot represent contradictory actual tiers or independent evidence.
        agents = [candidate.agent for candidate in request.candidates]
        if len(set(agents)) != len(agents):
            return self._fallback(request, "ambiguous_candidates")
        if not candidates:
            return self._fallback(request, "no_qualified_candidates")
        candidates.sort(key=lambda candidate: self._rank(request, candidate))
        winner = candidates[0]
        explored = False
        classifier = baseline.classifier
        if classifier is None:
            raise ValueError("qualified route requires a classifier")
        headroom = request.budget_headroom_fraction
        cheaper = [
            candidate for candidate in candidates if self._mean(candidate) < self._mean(winner)
        ]
        if (
            self._settings.explore_rate > 0
            and classifier.risk != "high"
            and headroom is not None
            and headroom > 0.5
            and cheaper
        ):
            draw = self._random_value()
            if isinstance(draw, bool) or not isinstance(draw, (int, float)) or not 0 <= draw < 1:
                raise ValueError("random_value must return a finite number in [0,1)")
            if draw < self._settings.explore_rate:
                index = int(draw / self._settings.explore_rate * len(cheaper))
                winner = cheaper[min(index, len(cheaper) - 1)]
                explored = True
        cell = self._cell(winner)
        return MetaChoice(
            agent=winner.agent,
            tier=winner.tier,
            baseline_agent=baseline.agent,
            baseline_tier=baseline.tier,
            shadow=self._settings.shadow,
            explored=explored,
            eligible=True,
            predicted_success=posterior_mean(cell),
            estimated_cost_usd=cell.mean_cost_usd,
            expected_cost_per_success_usd=expected_cost_per_success(cell),
            reasons=("qualified_cheaper_exploration" if explored else "minimum_expected_cost",),
        )

    def _bypass(self, request: MetaRequest) -> str | None:
        baseline = request.baseline
        if not self._settings.enabled:
            return "disabled"
        if baseline.layer in ("policy", "forced"):
            return "explicit_route"
        if baseline.tier == 0:
            return "tier0"
        if baseline.fanout:
            return "fanout"
        if baseline.classifier is None:
            return "missing_classifier"
        return None

    def _eligible(self, request: MetaRequest, candidate: AdaptiveCandidate) -> bool:
        baseline = request.baseline
        classifier = baseline.classifier
        cell = candidate.cell
        if (
            classifier is None
            or candidate.tier < baseline.tier
            or candidate.agent not in baseline.candidates
            or cell is None
            or cell.agent != candidate.agent
            or cell.task_type != classifier.task_type
            or cell.complexity != classifier.complexity
            or cell.evidence != request.evidence
        ):
            return False
        cost = expected_cost_per_success(cell)
        return (
            qualifies(
                cell,
                min_samples=self._settings.min_samples,
                success_threshold=self._settings.success_threshold,
            )
            and cost is not None
            and math.isfinite(cost)
        )

    @staticmethod
    def _cell(candidate: AdaptiveCandidate) -> BanditCell:
        if candidate.cell is None:
            raise ValueError("qualified candidate requires a cell")
        return candidate.cell

    def _mean(self, candidate: AdaptiveCandidate) -> float:
        mean = self._cell(candidate).mean_cost_usd
        if mean is None:
            raise ValueError("qualified candidate requires known costs")
        return mean

    def _rank(self, request: MetaRequest, candidate: AdaptiveCandidate) -> tuple[float, bool, str]:
        cost = expected_cost_per_success(self._cell(candidate))
        if cost is None:
            raise ValueError("qualified candidate requires a cost estimate")
        baseline = request.baseline
        return (
            cost,
            (candidate.agent, candidate.tier) != (baseline.agent, baseline.tier),
            candidate.agent,
        )

    def _fallback(self, request: MetaRequest, reason: str) -> MetaChoice:
        baseline = request.baseline
        return MetaChoice(
            agent=baseline.agent,
            tier=baseline.tier,
            baseline_agent=baseline.agent,
            baseline_tier=baseline.tier,
            shadow=self._settings.shadow,
            reasons=(reason,),
        )
