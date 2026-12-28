"""Text rendering of golden metadata without prompts or verification transcripts."""

from agentstack.contracts import GoldenEvaluationReport


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.1%}"


def _tokens(value: int | None) -> str:
    return "unknown" if value is None else str(value)


def render_eval(report: GoldenEvaluationReport) -> str:
    """Render observed evidence, explicit denominators and unknown measurements."""
    run = report.run
    routed = sum(case.executed and case.initial_tier is not None for case in report.cases)
    labeled = sum(case.executed and case.verified_pass is not None for case in report.cases)
    lines = [
        f"Golden evaluation {run.run_id}: {run.status} [evidence: {run.evidence}]",
        f"Manifest: {run.manifest_digest}; repository: {run.repo_hash}",
        f"Cases: {len(report.cases)}/{run.total_cases}; executed: {report.executed_count}",
        f"Verified passed: {report.passed_count}; pass rate: {_rate(report.pass_rate)} "
        f"(verified outcomes: {labeled}; unknown: {report.executed_count - labeled})",
        f"Routing accuracy: {_rate(report.routing_accuracy)}; "
        f"over-routing: {_rate(report.over_routing_rate)}; "
        f"under-routing: {_rate(report.under_routing_rate)} "
        f"(comparable executed cases: {routed}; excluded: {len(report.cases) - routed})",
        f"Known spend: ${report.known_spend_usd:.6f}; "
        f"unknown cost components: {'yes' if report.has_unknown_cost else 'no'}",
        f"Observed tokens in/out: {_tokens(report.tokens_in)}/{_tokens(report.tokens_out)}",
    ]
    for case in report.cases:
        lines.append(
            f"{case.case_id}: {case.status}; evidence={case.evidence}; "
            f"executed={case.executed}; error={case.error_code}"
        )
    return "\n".join(lines)
