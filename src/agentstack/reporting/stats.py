"""Truthful M5 metadata-only task aggregates and the preserved M4 comparison view."""

import math
import re
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentstack.adapters._common import estimate_cost, redact
from agentstack.context.measurement import TokenComparator
from agentstack.contracts import (
    AGENT_NAMES,
    AgentName,
    ProviderStats,
    StatsReport,
    TokenComparisonReport,
)
from agentstack.reporting import stats_data as data
from agentstack.telemetry.db_conn import Database

_UNRECORDED = [
    "Routing latency p50/p95 unavailable: no recorded routing-duration observations.",
    "Routing accuracy/over-routing unavailable: requires golden evaluation evidence (M6).",
    "L2/L3 agreement unavailable: requires shadow routing evidence (M6).",
]


def window(since: str) -> timedelta:
    """Parse a bounded positive Nh/Nd window without interpreting arbitrary expressions."""
    match = re.fullmatch(r"([1-9][0-9]{0,4})([hd])", since)
    if match is None:
        raise ValueError("window must be positive hours or days, e.g. 24h or 7d")
    count = int(match[1])
    return timedelta(hours=count) if match[2] == "h" else timedelta(days=count)


class TelemetryStats:
    """Satisfies StatsService using one nonwriting SQLite snapshot; construction touches nothing."""

    def __init__(
        self,
        db_path: Path,
        *,
        budgets: Mapping[AgentName, float] | None = None,
        baseline_model_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = Database(db_path)
        self._budgets = dict(budgets or {})
        if any(
            k not in AGENT_NAMES or isinstance(v, bool) or not math.isfinite(v) or v < 0
            for k, v in self._budgets.items()
        ):
            raise ValueError("provider budgets must be finite nonnegative daily limits")
        self._baseline = baseline_model_id
        self._now = now or (lambda: datetime.now(UTC))

    def report(self, since: str = "7d") -> StatsReport:
        """Compose task aggregates and separately snapshotted provenance-aware M6 metrics."""
        from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore

        report = self._base_report(since)
        adaptive = SqliteAdaptiveMetricsStore(self._db.path, now=self._now).snapshot(since)
        live = next((group for group in adaptive.groups if group.evidence == "live"), None)
        updates: dict[str, object] = {"adaptive": adaptive}
        unavailable = list(report.unavailable)
        if live is not None:
            updates.update(
                l2_l3_agreement=live.agreement_rate,
                routing_latency_p50_s=live.routing_latency_p50_s,
                routing_latency_p95_s=live.routing_latency_p95_s,
                routing_accuracy=live.routing_accuracy,
                over_routing_rate=live.over_routing_rate,
            )
            if live.routing_latency_count:
                unavailable = [text for text in unavailable if "Routing latency" not in text]
            if live.routed_count:
                unavailable = [text for text in unavailable if "Routing accuracy" not in text]
            if live.comparison_count:
                unavailable = [text for text in unavailable if "L2/L3" not in text]
        updates["unavailable"] = unavailable
        return StatsReport.model_validate(report.model_copy(update=updates).model_dump())

    def _base_report(self, since: str) -> StatsReport:
        """Aggregate tasks/all their attempts, retaining unknown and failed observations."""
        span = window(since)
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("stats clock must be timezone-aware")
        cutoff = now - span
        try:
            with self._db.read() as conn:
                if conn is None:
                    return self._aggregate(since, [], [], [], data.Admissions(False, False, []))
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                tables = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if version == 0 and not tables:
                    return self._aggregate(since, [], [], [], data.Admissions(False, False, []))
                if version not in (1, 2, 3, 4):
                    raise data.StatsDataError("Unsupported telemetry schema for stats.")
                tasks = data.tasks(conn, cutoff, version)
                selected = {task.task_id for task in tasks}
                attempts = data.attempts(conn, selected)
                pending = data.outstanding(
                    conn, selected, {(a.task_id, a.n): a for a in attempts}, version
                )
                comparisons = TokenComparator().compare(data.measurements(conn, cutoff, version))
                return self._aggregate(since, tasks, attempts, list(comparisons), pending)
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError) as exc:
            if isinstance(exc, data.StatsDataError):
                raise
            raise data.StatsDataError("Telemetry metadata is invalid or unavailable.") from exc

    def _aggregate(
        self,
        since: str,
        tasks: list[data.TaskData],
        attempts: list[data.AttemptData],
        comparisons: list[TokenComparisonReport],
        pending: data.Admissions,
    ) -> StatsReport:
        solved = sum(task.solved for task in tasks)
        by_task: dict[str, list[float]] = {}
        for attempt in attempts:
            if attempt.cost is not None:
                by_task.setdefault(attempt.task_id, []).append(attempt.cost)
        for charge in pending.supplemental_costs:
            by_task.setdefault(charge.task_id, []).append(charge.amount)
        observed = {ident: math.fsum(costs) for ident, costs in by_task.items()}
        # Terminal task totals are an overlapping aggregate, not another charge.
        # Retain legacy final totals without adding them to their per-call evidence.
        legacy_residual = math.fsum(
            max(task.known_cost - observed.get(task.task_id, 0.0), 0.0)
            for task in tasks
            if task.terminal
            and not math.isclose(
                task.known_cost, observed.get(task.task_id, 0.0), rel_tol=1e-12, abs_tol=1e-12
            )
        )
        known = math.fsum([*observed.values(), legacy_residual])
        unknown = (
            pending.cost_unknown
            or any(t.unknown_cost for t in tasks)
            or any(a.cost is None for a in attempts)
        )
        tin = (
            None
            if pending.tokens_incomplete or any(a.tokens_in is None for a in attempts)
            else sum(a.tokens_in or 0 for a in attempts)
        )
        tout = (
            None
            if pending.tokens_incomplete or any(a.tokens_out is None for a in attempts)
            else sum(a.tokens_out or 0 for a in attempts)
        )
        notes = list(_UNRECORDED)
        if pending.tokens_incomplete:
            notes.append(
                "Unlogged admissions prevent complete token totals; "
                "cost flags retain their separate known/unknown evidence."
            )
        if legacy_residual:
            notes.append(
                f"Known spend includes ${legacy_residual:.4f} from legacy final task totals "
                "without matching per-call attribution; "
                "provider totals cover observed charges only."
            )
        baseline = (
            estimate_cost(self._baseline, tin, tout)
            if self._baseline and self._baseline.startswith("claude-") and not legacy_residual
            else None
        )
        if baseline is None:
            notes.append(
                "All-Claude estimate unavailable: requires an exact priced Claude model "
                "and fully known token counts."
            )
        providers = []
        for agent in AGENT_NAMES:
            calls = [attempt for attempt in attempts if attempt.agent == agent]
            providers.append(
                ProviderStats(
                    agent=agent,
                    calls=len(calls),
                    known_spend_usd=math.fsum(
                        [
                            *(a.cost for a in calls if a.cost is not None),
                            *(c.amount for c in pending.supplemental_costs if c.agent == agent),
                        ]
                    ),
                    unknown_cost_calls=sum(a.cost is None for a in calls),
                    daily_budget_usd=self._budgets.get(agent),
                )
            )
        return StatsReport(
            since=since,
            task_count=len(tasks),
            solved_count=solved,
            attempt_count=len(attempts),
            known_spend_usd=known,
            has_unknown_cost=unknown,
            tokens_in=tin,
            tokens_out=tout,
            local_share=sum(a.agent == "local" for a in attempts) / len(attempts)
            if attempts
            else None,
            escalation_rate=sum(t.escalations > 0 for t in tasks) / len(tasks) if tasks else None,
            cost_per_solved_usd=known / solved if solved and not unknown else None,
            estimated_all_claude_usd=baseline,
            estimated_cost_avoided_usd=baseline - known
            if baseline is not None and not unknown
            else None,
            providers=providers,
            comparisons=comparisons,
            unavailable=notes,
        )


def _value(value: float | int | None, *, percent: bool = False) -> str:
    if value is None:
        return "unavailable"
    return f"{value:.1%}" if percent else str(value)


def render_stats(report: StatsReport) -> str:
    """Render text-only aggregates plus the unchanged M4 comparison semantics and labels."""
    report = StatsReport.model_validate_json(report.model_dump_json())
    partial = " (partial; additional cost unknown)" if report.has_unknown_cost else ""
    lines = [
        f"Stats for tasks created within {report.since}; all their logged attempts included.",
        f"Tasks: {report.task_count}; solved: {report.solved_count}; "
        f"logged attempts: {report.attempt_count}",
        f"Known spend: ${report.known_spend_usd:.4f}{partial}",
        f"Reported attempt tokens: input={_value(report.tokens_in)} "
        f"output={_value(report.tokens_out)}",
        f"Local share: {_value(report.local_share, percent=True)}; "
        f"escalation rate: {_value(report.escalation_rate, percent=True)}",
        f"Cost per solved task USD: {_value(report.cost_per_solved_usd)}",
        f"Estimated all-Claude baseline USD: {_value(report.estimated_all_claude_usd)}; "
        f"estimated cost avoided USD: {_value(report.estimated_cost_avoided_usd)}",
    ]
    lines += [
        f"  {p.agent}: {p.calls} logged calls; ${p.known_spend_usd:.4f} known "
        "(logged fees + nonduplicated settled admissions); "
        f"{p.unknown_cost_calls} unknown-cost logged calls; "
        f"configured daily limit USD={_value(p.daily_budget_usd)}"
        for p in report.providers
    ]
    lines += report.unavailable
    lines.append("Token comparison: reported provider input+output plus local packing overhead.")
    if not report.comparisons:
        lines.append("No token comparisons recorded in this window.")
    if not any(c.evidence == "live" for c in report.comparisons):
        lines.append(
            "No live comparison is recorded. Fake/unverified evidence is not live acceptance."
        )
    for comparison in report.comparisons:
        lines.append(f"Experiment {redact(comparison.experiment_id)} [{comparison.evidence}]")
        for pair in comparison.pairs:
            values = (
                f"baseline={pair.baseline_tokens} brief={pair.brief_tokens} "
                f"saved={pair.saved_tokens:+d}"
                if pair.saved_tokens is not None
                else "tokens/savings unknown or incomparable"
            )
            lines.append(f"  {redact(pair.sample_id)}: {pair.status}; {values}")
        if comparison.complete:
            lines.append(
                f"  Total baseline={comparison.baseline_tokens} brief={comparison.brief_tokens} "
                f"saved={comparison.saved_tokens}; complete data, not milestone acceptance."
            )
        else:
            lines.append("  Aggregate totals/savings unavailable: incomplete comparison.")
    if report.adaptive is not None:
        from agentstack.reporting.adaptive_render import render_adaptive

        lines.append(render_adaptive(report.adaptive))
    return "\n".join(lines)
