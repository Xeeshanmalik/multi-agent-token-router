"""Plain-text rendering of provenance-separated adaptive/evaluation metadata."""

from agentstack.contracts import AdaptiveMetricsReport


def _number(value: float | int | None, *, suffix: str = "") -> str:
    return "unavailable" if value is None else f"{value:.6g}{suffix}"


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.1%}"


def render_adaptive(report: AdaptiveMetricsReport) -> str:
    """Render counters/estimates without identities, source text, paths or transcripts."""
    # Revalidation prevents bypassed instances from injecting arbitrary labels/text.
    report = AdaptiveMetricsReport.model_validate_json(report.model_dump_json())
    lines = ["Adaptive routing and golden evaluation"]
    if not report.groups:
        lines.append("No adaptive/evaluation observations available.")
    for group in report.groups:
        lines.extend(
            [
                f"Evidence: {group.evidence}",
                f"Decisions: {group.decision_count}; eligible: {group.eligible_count}; "
                f"excluded (disabled/cold-start/ineligible): {group.excluded_count}",
                f"L2/L3 initial agent+tier agreement: {_rate(group.agreement_rate)} "
                f"({group.agreement_count}/{group.comparison_count} comparable)",
                f"Estimated counterfactual costs ({group.estimated_cost_comparable_count} pairs): "
                f"baseline USD {_number(group.estimated_baseline_cost_usd)}; "
                f"proposed USD {_number(group.estimated_shadow_cost_usd)}; "
                f"baseline minus proposed USD {_number(group.estimated_cost_delta_usd)}",
                f"Routing latency (nearest-rank quantiles, n={group.routing_latency_count}): "
                f"p50 {_number(group.routing_latency_p50_s, suffix='s')}; "
                f"p95 {_number(group.routing_latency_p95_s, suffix='s')}",
                f"Golden runs: {group.run_count}; recorded cases: {group.case_count}; "
                f"executed: {group.executed_count}",
                f"Initial route vs supplied cheapest-known-passing tier: "
                f"exact {_rate(group.routing_accuracy)} ({group.routing_correct_count}/"
                f"{group.routed_count}); over {_rate(group.over_routing_rate)} "
                f"({group.over_routed_count}); under {_rate(group.under_routing_rate)} "
                f"({group.under_routed_count}); excluded skipped/undispatched/unknown-route: "
                f"{group.case_count - group.routed_count}",
                f"Verified pass rate: {_rate(group.pass_rate)} "
                f"({group.passed_count}/{group.verified_count} known verification outcomes)",
                f"Known observed spend: USD {_number(group.known_spend_usd)}; "
                f"unknown cost present: {'yes' if group.has_unknown_cost else 'no'}",
                f"Observed executed tokens: input {_number(group.tokens_in)}; "
                f"output {_number(group.tokens_out)}",
            ]
        )
    lines.append("Estimates are not measured savings or proof of an unchosen route's success.")
    return "\n".join(lines)
