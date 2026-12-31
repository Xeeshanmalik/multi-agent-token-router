"""Metadata-only M6 aggregates, partitioned by provenance.

Latency quantiles use nearest rank: sorted_values[ceil(p * n) - 1]. Estimated
delta is baseline minus proposed cost; a negative value means a higher estimate.
Neither route agreement nor estimated delta measures counterfactual success.
"""

import math
from collections.abc import Callable, Hashable, Sequence
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from agentstack.contracts import (
    AdaptiveMetricsGroup,
    AdaptiveMetricsReport,
    AdaptiveObservation,
    EvidenceKind,
    GoldenCaseResult,
    GoldenRunRecord,
)

MAX_ROWS = 100_000
MAX_PAYLOAD_BYTES = 16_384
_T = TypeVar("_T", bound=BaseModel)


def validated[T: BaseModel](record: T, model: type[T]) -> T:
    """Revalidate bounded records, including instances built without validation."""
    try:
        payload = record.model_dump_json()
        if len(payload.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError
        return model.model_validate_json(payload)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid adaptive metrics metadata.") from None


def _unique[T: BaseModel](
    records: Sequence[T], model: type[T], key: Callable[[T], Hashable]
) -> list[T]:
    if len(records) > MAX_ROWS:
        raise ValueError("Adaptive metrics population exceeds read limit.")
    found: dict[Hashable, T] = {}
    for supplied in records:
        record = validated(supplied, model)
        ident = key(record)
        if ident in found and found[ident] != record:
            raise ValueError("Conflicting adaptive metrics metadata.")
        found[ident] = record
    return list(found.values())


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _tokens(cases: Sequence[GoldenCaseResult], *, inputs: bool) -> int | None:
    if any(
        not case.executed
        and case.has_unknown_cost
        and case.error_code in ("execution_error", "cancelled")
        for case in cases
    ):
        return None
    counts = [
        case.tokens_in if inputs else case.tokens_out
        for case in cases
        if case.executed and case.status != "skipped"
    ]
    return (
        sum(value for value in counts if value is not None)
        if counts and all(value is not None for value in counts)
        else None
    )


def _group(
    evidence: EvidenceKind,
    decisions: Sequence[AdaptiveObservation],
    runs: Sequence[GoldenRunRecord],
    cases: Sequence[GoldenCaseResult],
) -> AdaptiveMetricsGroup:
    eligible = [record for record in decisions if record.eligible]
    agreement = sum(
        (record.baseline_agent, record.baseline_tier)
        == (record.proposed_agent, record.proposed_tier)
        for record in eligible
    )
    costs = [
        (record.estimated_baseline_cost_usd, record.estimated_shadow_cost_usd)
        for record in eligible
        if record.estimated_baseline_cost_usd is not None
        and record.estimated_shadow_cost_usd is not None
    ]
    baseline = math.fsum(pair[0] for pair in costs) if costs else None
    proposed = math.fsum(pair[1] for pair in costs) if costs else None
    latency = sorted(record.routing_duration_s for record in decisions)
    executed = [case for case in cases if case.executed and case.status != "skipped"]
    routed = [case for case in executed if case.initial_tier is not None]
    exact = sum(case.initial_tier == case.cheapest_tier for case in routed)
    over = sum(
        case.initial_tier > case.cheapest_tier for case in routed if case.initial_tier is not None
    )
    under = len(routed) - exact - over
    verified = [case for case in executed if case.verified_pass is not None]
    passed = sum(case.verified_pass is True for case in verified)
    return AdaptiveMetricsGroup(
        evidence=evidence,
        decision_count=len(decisions),
        eligible_count=len(eligible),
        comparison_count=len(eligible),
        agreement_count=agreement,
        excluded_count=len(decisions) - len(eligible),
        agreement_rate=_rate(agreement, len(eligible)),
        estimated_cost_comparable_count=len(costs),
        estimated_baseline_cost_usd=baseline,
        estimated_shadow_cost_usd=proposed,
        estimated_cost_delta_usd=(
            baseline - proposed if baseline is not None and proposed is not None else None
        ),
        routing_latency_count=len(latency),
        routing_latency_p50_s=latency[math.ceil(0.5 * len(latency)) - 1] if latency else None,
        routing_latency_p95_s=latency[math.ceil(0.95 * len(latency)) - 1] if latency else None,
        run_count=len(runs),
        case_count=len(cases),
        executed_count=len(executed),
        routed_count=len(routed),
        routing_correct_count=exact,
        over_routed_count=over,
        under_routed_count=under,
        routing_accuracy=_rate(exact, len(routed)),
        over_routing_rate=_rate(over, len(routed)),
        under_routing_rate=_rate(under, len(routed)),
        verified_count=len(verified),
        passed_count=passed,
        pass_rate=_rate(passed, len(verified)),
        known_spend_usd=math.fsum(case.known_cost_usd for case in cases),
        has_unknown_cost=any(case.has_unknown_cost for case in cases),
        tokens_in=_tokens(cases, inputs=True),
        tokens_out=_tokens(cases, inputs=False),
    )


def summarize_adaptive(
    observations: Sequence[AdaptiveObservation],
    runs: Sequence[GoldenRunRecord],
    cases: Sequence[GoldenCaseResult],
) -> AdaptiveMetricsReport:
    """Aggregate unique validated metadata with explicit denominators and evidence groups.

    All eligible predictions are comparable: contracts require both initial agent/tier
    pairs. Ineligible rows count as exclusions. Golden routing includes failed executed
    cases; skipped/undispatched or unknown initial routes never enter its denominator.
    Spend covers every receipt; token totals cover executed non-skipped cases only and
    remain unavailable with no execution, any missing field in that direction, or
    an error/cancellation receipt whose execution remains unconfirmed.
    """
    decisions = _unique(observations, AdaptiveObservation, lambda row: row.task_id)
    run_rows = _unique(runs, GoldenRunRecord, lambda row: row.run_id)
    case_rows = _unique(cases, GoldenCaseResult, lambda row: (row.run_id, row.case_id))
    parents = {run.run_id: run for run in run_rows}
    counts: dict[str, int] = {}
    for case in case_rows:
        parent = parents.get(case.run_id)
        if parent is None or parent.evidence != case.evidence:
            raise ValueError("Golden case has missing or inconsistent run metadata.")
        counts[case.run_id] = counts.get(case.run_id, 0) + 1
        if counts[case.run_id] > parent.total_cases:
            raise ValueError("Golden case population exceeds run size.")
    groups = []
    for evidence in ("fake", "live", "unverified"):
        selected_decisions = [row for row in decisions if row.evidence == evidence]
        selected_runs = [row for row in run_rows if row.evidence == evidence]
        selected_cases = [row for row in case_rows if row.evidence == evidence]
        if selected_decisions or selected_runs or selected_cases:
            try:
                groups.append(_group(evidence, selected_decisions, selected_runs, selected_cases))
            except (ValidationError, OverflowError, ValueError):
                raise ValueError("Adaptive metrics aggregate exceeds numeric bounds.") from None
    return AdaptiveMetricsReport(since="all", groups=tuple(groups))
