"""M5 read-only aggregate/token-comparison stats and a fixed-loopback dashboard."""

import sqlite3
from datetime import datetime
from pathlib import Path

import typer
from pydantic import ValidationError

from agentstack.config import ConfigError, load_config
from agentstack.contracts import AgentName, StatsService


def _service(database: Path, now: datetime | None = None) -> StatsService:
    from agentstack.reporting.stats import TelemetryStats

    budgets: dict[AgentName, float] | None = None
    try:
        configured = load_config(Path.cwd()).budgets.usd_per_day
        budgets = {
            "claude": configured.claude,
            "codex": configured.codex,
            "google": configured.google,
        }
    except (ConfigError, OSError, ValueError):
        pass  # Invalid optional budget configuration cannot manufacture a budget value.
    return TelemetryStats(database, budgets=budgets, now=(lambda: now) if now is not None else None)


def _failure(exc: Exception) -> None:
    # Validation errors contain raw values; SQLite corruption is never printed verbatim.
    message = (
        "invalid context measurement record"
        if "context measurement" in str(exc).lower()
        else "invalid or unavailable stats metadata"
    )
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1) from exc


def show(since: str, database: Path, *, now: datetime | None = None) -> None:
    """Display only recorded observations; no creation, migration, models or experiments."""
    from agentstack.reporting.stats import render_stats, window

    try:
        window(since)
    except ValueError as exc:
        raise typer.BadParameter("window must be positive hours or days, e.g. 24h or 7d") from exc

    try:
        report = _service(database, now).report(since)
        typer.echo(render_stats(report))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, ValidationError) as exc:
        _failure(exc)


def serve(since: str, database: Path) -> None:
    """Serve metadata on loopback until interrupted; never auto-open a browser."""
    from agentstack.reporting.dashboard import Dashboard
    from agentstack.reporting.stats import window

    try:
        window(since)
    except ValueError as exc:
        raise typer.BadParameter("window must be positive hours or days, e.g. 24h or 7d") from exc

    try:
        stats = _service(database)
        stats.report(since)  # Validate the requested window/database before binding.
        dashboard = Dashboard(stats, default_since=since)
        typer.echo("Dashboard: http://127.0.0.1:8765 (Ctrl-C to stop)")
        dashboard.serve()
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        _failure(exc)
