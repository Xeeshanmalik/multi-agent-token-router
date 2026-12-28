"""M5 metadata-only stats. Unrecorded evidence stays unavailable, never zero."""

from pydantic import Field

from agentstack._adaptive_models import AdaptiveMetricsReport
from agentstack._contract_base import AgentName, _Record
from agentstack._measurement_models import TokenComparisonReport


class ProviderStats(_Record):
    """Observed provider spend/calls and optional configured budget in the requested window."""

    agent: AgentName
    calls: int = Field(ge=0)
    known_spend_usd: float = Field(ge=0, allow_inf_nan=False)
    unknown_cost_calls: int = Field(ge=0)
    daily_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class StatsReport(_Record):
    """Aggregates contain no task text, summaries, paths, session IDs or transcripts."""

    since: str
    task_count: int = Field(ge=0)
    solved_count: int = Field(ge=0)
    attempt_count: int = Field(ge=0)
    known_spend_usd: float = Field(ge=0, allow_inf_nan=False)
    has_unknown_cost: bool
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    local_share: float | None = Field(default=None, ge=0, le=1)
    escalation_rate: float | None = Field(default=None, ge=0, le=1)
    cost_per_solved_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    over_routing_rate: float | None = Field(default=None, ge=0, le=1)
    routing_accuracy: float | None = Field(default=None, ge=0, le=1)
    l2_l3_agreement: float | None = Field(default=None, ge=0, le=1)
    routing_latency_p50_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    routing_latency_p95_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    estimated_all_claude_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    estimated_cost_avoided_usd: float | None = Field(default=None, allow_inf_nan=False)
    providers: list[ProviderStats] = Field(default_factory=list)
    comparisons: list[TokenComparisonReport] = Field(default_factory=list)
    unavailable: list[str] = Field(default_factory=list)
    adaptive: AdaptiveMetricsReport | None = None
