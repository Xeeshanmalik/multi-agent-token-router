"""M4's read-only token comparison view; general dashboards arrive in M5."""

import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer

from agentstack.adapters._common import redact
from agentstack.context.measurement import TokenComparator
from agentstack.telemetry.context_measurements import SqliteContextMeasurementStore


def show(since: str, database: Path, *, now: datetime | None = None) -> None:
    """Display recorded comparison evidence without calls, probes, creation or migration."""
    match = re.fullmatch(r"([1-9][0-9]{0,4})([hd])", since)
    if match is None:
        raise typer.BadParameter("window must be positive hours or days, e.g. 24h or 7d")
    count = int(match[1])
    delta = timedelta(hours=count) if match[2] == "h" else timedelta(days=count)
    try:
        records = SqliteContextMeasurementStore(database).list(
            since=(now or datetime.now(UTC)) - delta
        )
        reports = TokenComparator().compare(records)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        typer.echo(f"Error: {redact(str(exc))}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Token comparison: reported provider input+output plus local packing overhead.")
    if not reports:
        typer.echo("No token comparisons recorded in this window.")
    if not any(report.evidence == "live" for report in reports):
        typer.echo(
            "No live comparison is recorded. Fake/unverified evidence is not live acceptance."
        )
    for report in reports:
        typer.echo(f"Experiment {redact(report.experiment_id)} [{report.evidence}]")
        for pair in report.pairs:
            values = (
                f"baseline={pair.baseline_tokens} brief={pair.brief_tokens} "
                f"saved={pair.saved_tokens:+d}"
                if pair.saved_tokens is not None
                else "tokens/savings unknown or incomparable"
            )
            typer.echo(f"  {redact(pair.sample_id)}: {pair.status}; {values}")
        if report.complete:
            typer.echo(
                f"  Total baseline={report.baseline_tokens} brief={report.brief_tokens} "
                f"saved={report.saved_tokens}; complete data, not milestone acceptance."
            )
        else:
            typer.echo("  Aggregate totals/savings unavailable: incomplete comparison.")
