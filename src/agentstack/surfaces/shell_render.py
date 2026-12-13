"""Bounded terminal rendering of the shared, already egress-checked surface records."""

import re

from rich.console import Console
from rich.table import Table
from rich.text import Text

from agentstack.contracts import StatsReport, SurfaceResponse, TaskView
from agentstack.director.routing_secrets import redact

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.S,
)


def safe_text(text: str, limit: int = 12000) -> str:
    """Redact recognized secrets and remove terminal control sequences before display."""
    text = _PRIVATE_KEY.sub("[REDACTED]", text)
    cleaned = "".join(c for c in redact(text) if c in "\n\t" or c.isprintable())
    return cleaned[:limit]


def _task(console: Console, task: TaskView) -> None:
    cost = "unknown" if task.cost_usd is None else f"${task.cost_usd:.4f} known"
    if task.cost_unknown:
        cost += "; additional cost unknown"
    console.print(
        Text(safe_text(f"{task.task_id}  {task.status.value}  {task.agent or 'unrouted'}  {cost}"))
    )
    if task.summary:
        console.print(Text(safe_text(task.summary, 2000)))
    if task.files_changed:
        console.print(Text(safe_text("Files: " + ", ".join(task.files_changed))))


def _stats(console: Console, report: StatsReport) -> None:
    table = Table("Metric", "Observed value")
    values: list[tuple[str, object]] = [
        ("Tasks", report.task_count),
        ("Solved", report.solved_count),
        ("Attempts", report.attempt_count),
        ("Known spend USD", report.known_spend_usd),
        ("Unknown additional cost", report.has_unknown_cost),
        ("Input tokens", report.tokens_in),
        ("Output tokens", report.tokens_out),
        ("Local share", report.local_share),
        ("Escalation rate", report.escalation_rate),
        ("Cost per solved USD", report.cost_per_solved_usd),
        ("Routing accuracy", report.routing_accuracy),
        ("Over-routing", report.over_routing_rate),
        ("L2/L3 agreement", report.l2_l3_agreement),
        ("Routing latency p50", report.routing_latency_p50_s),
        ("Routing latency p95", report.routing_latency_p95_s),
        ("Estimated all-Claude USD", report.estimated_all_claude_usd),
        ("Estimated avoided USD", report.estimated_cost_avoided_usd),
    ]
    for name, value in values:
        table.add_row(name, "unavailable" if value is None else str(value))
    console.print(table)
    for reason in report.unavailable:
        console.print(Text(safe_text(reason, 1000)))
    for comparison in report.comparisons:
        console.print(
            Text(safe_text(f"Comparison {comparison.experiment_id} [{comparison.evidence}]"))
        )
        for pair in comparison.pairs:
            console.print(
                Text(safe_text(f"  {pair.sample_id}: {pair.status}; saved={pair.saved_tokens}"))
            )
    if not any(row.evidence == "live" for row in report.comparisons):
        console.print("No live comparison is recorded. Fake evidence is not live acceptance.")


def render_response(console: Console, response: SurfaceResponse) -> None:
    """Render typed projections; rich markup is never taken from tasks or results."""
    if response.message:
        console.print(Text(safe_text(response.message, 2000)))
    if response.needs_approval:
        console.print("Approval is required; nothing further was authorized.")
    if response.decision is not None:
        decision = response.decision
        cost = (
            "unknown reservation"
            if decision.estimated_cost_usd is None
            else (f"${decision.estimated_cost_usd:.2f} reservation quote")
        )
        console.print(Text(safe_text(f"Route: {decision.agent} tier {decision.tier}; {cost}")))
        for reason in decision.reasons:
            console.print(Text(safe_text("  " + reason, 1000)))
    if response.task is not None:
        _task(console, response.task)
    for task in response.tasks:
        _task(console, task)
    if response.brief is not None:
        console.print(Text(safe_text(response.brief.text, 6000)))
    if response.stats is not None:
        _stats(console, response.stats)
