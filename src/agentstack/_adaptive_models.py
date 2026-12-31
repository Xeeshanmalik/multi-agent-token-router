"""Coordinator-owned M6 adaptive records; public imports use contracts."""

from typing import Annotated, Self

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from agentstack._context_models import EvidenceKind
from agentstack._contract_base import AgentName, _Record
from agentstack._contract_models import RoutingDecision

Count = Annotated[int, Field(ge=0, strict=True)]
Cost = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
Rate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)]
Kind = Annotated[
    str,
    Field(pattern=r"^(question|edit|bugfix|feature|refactor|test|review|audit|research|docs|ops)$"),
]


class BanditCell(_Record):
    """Observed labeled samples; priors and unknown costs are never observed zeros."""

    task_type: Kind
    complexity: int = Field(ge=1, le=5, strict=True)
    agent: AgentName
    evidence: EvidenceKind = "live"
    successes: Count = 0
    failures: Count = 0
    known_cost_samples: Count = 0
    unknown_cost_samples: Count = 0
    known_cost_total_usd: Cost = 0.0

    @model_validator(mode="after")
    def _counts(self) -> Self:
        if self.known_cost_samples + self.unknown_cost_samples != self.samples:
            raise ValueError("cost and outcome sample counts differ")
        if not self.known_cost_samples and self.known_cost_total_usd:
            raise ValueError("cost without observed samples")
        return self

    @property
    def samples(self) -> int:
        """Number of labeled outcomes, excluding the prior."""
        return self.successes + self.failures

    @property
    def alpha(self) -> int:
        """Posterior success parameter with a Beta(1,1) prior."""
        return self.successes + 1

    @property
    def beta(self) -> int:
        """Posterior failure parameter with a Beta(1,1) prior."""
        return self.failures + 1

    @property
    def mean_cost_usd(self) -> float | None:
        """Observed mean, unavailable without any known-cost sample."""
        return (
            self.known_cost_total_usd / self.known_cost_samples if self.known_cost_samples else None
        )


class AdaptiveCandidate(_Record):
    """Coordinator-approved provider and actual tier with optional observations."""

    agent: AgentName
    tier: int = Field(ge=1, le=3, strict=True)
    cell: BanditCell | None = None


class MetaRequest(_Record):
    """Guarded candidates and evidence only; no request-granted authority."""

    baseline: RoutingDecision
    candidates: tuple[AdaptiveCandidate, ...] = Field(max_length=4)
    budget_headroom_fraction: Rate | None = None
    evidence: EvidenceKind = "live"


class MetaChoice(_Record):
    """Prediction separate from execution and consent."""

    agent: AgentName
    tier: int = Field(ge=0, le=3, strict=True)
    baseline_agent: AgentName
    baseline_tier: int = Field(ge=0, le=3, strict=True)
    shadow: StrictBool
    explored: StrictBool = False
    eligible: StrictBool = False
    predicted_success: Rate | None = None
    estimated_cost_usd: Cost | None = None
    expected_cost_per_success_usd: Cost | None = None
    reasons: tuple[Annotated[str, Field(max_length=300)], ...] = Field(default=(), max_length=12)


class LearningOutcome(_Record):
    """One coordinator-derived initial-worker outcome per original task."""

    task_id: str = Field(min_length=1, max_length=160)
    created_at: AwareDatetime
    evidence: EvidenceKind
    task_type: Kind
    complexity: int = Field(ge=1, le=5, strict=True)
    agent: AgentName
    success: StrictBool | None
    cost_usd: Cost | None


class AdaptiveObservation(_Record):
    """Metadata-only initial-route evidence, including noneligible fallback exclusions."""

    task_id: str = Field(min_length=1, max_length=160)
    created_at: AwareDatetime
    evidence: EvidenceKind
    baseline_agent: AgentName
    baseline_tier: int = Field(ge=0, le=3, strict=True)
    proposed_agent: AgentName
    proposed_tier: int = Field(ge=0, le=3, strict=True)
    eligible: StrictBool
    shadow: StrictBool
    applied: StrictBool
    explored: StrictBool
    routing_duration_s: Cost
    estimated_baseline_cost_usd: Cost | None = None
    estimated_shadow_cost_usd: Cost | None = None

    @model_validator(mode="after")
    def _authority(self) -> Self:
        if self.shadow and self.applied:
            raise ValueError("shadow predictions cannot be applied")
        if not self.eligible and (self.applied or self.explored):
            raise ValueError("ineligible prediction cannot apply or explore")
        return self


class AdaptiveMetricsGroup(_Record):
    """Explicit denominators and unknown evidence for a single provenance partition."""

    evidence: EvidenceKind
    decision_count: Count = 0
    eligible_count: Count = 0
    comparison_count: Count = 0
    agreement_count: Count = 0
    excluded_count: Count = 0
    agreement_rate: Rate | None = None
    estimated_cost_comparable_count: Count = 0
    estimated_baseline_cost_usd: Cost | None = None
    estimated_shadow_cost_usd: Cost | None = None
    estimated_cost_delta_usd: float | None = Field(default=None, allow_inf_nan=False)
    routing_latency_count: Count = 0
    routing_latency_p50_s: Cost | None = None
    routing_latency_p95_s: Cost | None = None
    run_count: Count = 0
    case_count: Count = 0
    executed_count: Count = 0
    routed_count: Count = 0
    routing_correct_count: Count = 0
    over_routed_count: Count = 0
    under_routed_count: Count = 0
    routing_accuracy: Rate | None = None
    over_routing_rate: Rate | None = None
    under_routing_rate: Rate | None = None
    verified_count: Count = 0
    passed_count: Count = 0
    pass_rate: Rate | None = None
    known_spend_usd: Cost = 0.0
    has_unknown_cost: StrictBool = False
    tokens_in: Count | None = None
    tokens_out: Count | None = None


class AdaptiveMetricsReport(_Record):
    """Separate evidence groups; no prompts, paths, transcripts or session identifiers."""

    since: str = Field(min_length=1, max_length=20)
    groups: tuple[AdaptiveMetricsGroup, ...] = Field(default=(), max_length=3)
