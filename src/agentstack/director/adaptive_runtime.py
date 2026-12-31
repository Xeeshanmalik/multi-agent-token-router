"""Coordinator composition of pure L3 choices, runtime evidence and terminal learning."""

from collections.abc import Sequence
from datetime import datetime

from agentstack.config import Config
from agentstack.contracts import (
    AdaptiveCandidate,
    AdaptiveMetricsStore,
    AdaptiveObservation,
    AgentName,
    BanditStore,
    EvidenceKind,
    LearningOutcome,
    MetaRequest,
    MetaRoutingService,
    RoutingDecision,
    TaskRecord,
    TaskStatus,
)


class AdaptiveLifecycle:
    """Read predictions during planning; write observations only during actual execution."""

    def __init__(
        self,
        config: Config,
        router: MetaRoutingService,
        bandit: BanditStore,
        metrics: AdaptiveMetricsStore,
        *,
        evidence: EvidenceKind,
        learn: bool = True,
    ) -> None:
        self._config, self._router, self._bandit, self._metrics = config, router, bandit, metrics
        self._evidence, self._learn = evidence, learn

    def choose(
        self,
        baseline: RoutingDecision,
        keys: Sequence[tuple[AgentName, int]],
        allowed: Sequence[AgentName],
        headroom: float | None,
        *,
        created_at: datetime,
        duration_s: float,
    ) -> tuple[RoutingDecision, AdaptiveObservation]:
        """Use only already guarded available keys; never expand L1/L2/budget authority."""
        source: EvidenceKind = "fake" if self._evidence == "fake" else "live"
        classifier = baseline.classifier
        cells = (
            self._bandit.cells(classifier.task_type, classifier.complexity, evidence=source)
            if classifier is not None
            and self._config.routing.meta_router.enabled
            and baseline.layer not in ("policy", "forced")
            and baseline.tier > 0
            and not baseline.fanout
            else ()
        )
        by_agent = {cell.agent: cell for cell in cells}
        candidates = tuple(
            AdaptiveCandidate(agent=agent, tier=tier, cell=by_agent.get(agent))
            for agent, tier in keys
            if agent in allowed and 1 <= tier <= 3 and tier >= baseline.tier
        )
        proposal = self._router.choose(
            MetaRequest(
                baseline=baseline,
                candidates=candidates,
                budget_headroom_fraction=headroom,
                evidence=source,
            )
        )
        matching = any(c.agent == proposal.agent and c.tier == proposal.tier for c in candidates)
        if proposal.eligible and not matching:
            raise ValueError("adaptive router widened eligible candidates")
        apply = proposal.eligible and not proposal.shadow
        changes: dict[str, object] = {
            "shadow_choice": proposal.agent if proposal.eligible else None
        }
        if apply:
            changes.update(agent=proposal.agent, tier=proposal.tier, layer="meta_router")
        changes["reasons"] = [*baseline.reasons, *proposal.reasons]
        decision = RoutingDecision.model_validate(baseline.model_copy(update=changes).model_dump())
        base = by_agent.get(baseline.agent)
        baseline_cost = (
            base.mean_cost_usd
            if base is not None
            and base.unknown_cost_samples == 0
            and base.samples >= self._config.routing.meta_router.min_samples
            else None
        )
        observation = AdaptiveObservation(
            task_id=baseline.task_id,
            created_at=created_at,
            evidence=self._evidence,
            baseline_agent=baseline.agent,
            baseline_tier=baseline.tier,
            proposed_agent=proposal.agent,
            proposed_tier=proposal.tier,
            eligible=proposal.eligible,
            shadow=proposal.shadow,
            applied=apply,
            explored=proposal.explored,
            routing_duration_s=duration_s,
            estimated_baseline_cost_usd=baseline_cost,
            estimated_shadow_cost_usd=proposal.estimated_cost_usd,
        )
        return decision, observation

    def observe(self, observation: AdaptiveObservation) -> None:
        """Persist one actual initial-route observation after its task exists."""
        self._metrics.record_decision(observation)

    def finish(self, record: TaskRecord) -> None:
        """Learn at most once from verified initial workers; eval can disable learning."""
        if not self._learn or record.decision is None or record.decision.classifier is None:
            return
        workers = [a for a in record.attempts if a.role == "worker"]
        if not workers:
            return
        first = workers[0]
        failed = (
            not first.result.ok
            or first.result.worker_status in ("partial", "failed")
            or (first.verification is not None and not first.verification.passed)
            or first.review_passed is False
            or record.review_passed is False
            or len(workers) > 1
            or record.escalations > 0
        )
        verified = first.verification is not None and first.verification.passed
        reviewed = not record.requires_review or record.review_passed is True
        success = (
            False
            if failed
            else True
            if verified
            and reviewed
            and first.result.worker_status == "done"
            and record.status is TaskStatus.PASSED
            else None
        )
        classifier = record.decision.classifier
        cost = None if record.has_unknown_cost else record.known_cost_usd
        self._bandit.record(
            LearningOutcome(
                task_id=record.id,
                created_at=record.created_at,
                evidence=self._evidence,
                task_type=classifier.task_type,
                complexity=classifier.complexity,
                agent=first.decision.agent,
                success=success,
                cost_usd=cost,
            )
        )
