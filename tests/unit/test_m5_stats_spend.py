"""Known spend survives active-task snapshots and deduplicates settlement evidence."""

import sqlite3
from pathlib import Path

import pytest
from test_m5_stats_fixtures import NOW, attempt, database, task

from agentstack.reporting.stats import TelemetryStats, render_stats
from agentstack.reporting.stats_data import StatsDataError


def settled(
    conn: sqlite3.Connection,
    *,
    ident: str = "task",
    n: int = 1,
    cost: float = 1.25,
    agent: str = "codex",
) -> None:
    """Record an actual settled fee, independently from whether an attempt was logged."""
    conn.execute(
        "INSERT INTO budget_reservations (id,task_id,n,agent,role,day,hour,reserved_usd,"
        "actual_usd,status,started,created_at) VALUES (?, ?, ?, ?,'worker','2026-12-12',"
        "10,2,?,'settled',1,?)",
        (f"{ident}-{n}", ident, n, agent, cost, NOW.isoformat()),
    )
    conn.commit()


def test_running_task_uses_logged_fees_before_final_total_update(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, status="running", cost=0)
    attempt(conn, agent="codex", cost=1.25)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.known_spend_usd == 1.25
    assert report.has_unknown_cost is False
    assert report.tokens_in == 10
    provider = next(p for p in report.providers if p.agent == "codex")
    assert provider.known_spend_usd == 1.25
    assert provider.calls == 1


def test_settled_unlogged_admission_retains_fee_and_unknown_usage(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, status="running", cost=0)
    settled(conn)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.known_spend_usd == 1.25
    assert report.has_unknown_cost is False
    assert report.tokens_in is None
    assert report.tokens_out is None
    assert report.attempt_count == 0
    provider = next(p for p in report.providers if p.agent == "codex")
    assert provider.known_spend_usd == 1.25
    assert provider.calls == 0
    assert "0 logged calls" in render_stats(report)
    assert "nonduplicated settled admissions" in render_stats(report)


def test_logged_attempt_and_matching_settlement_are_one_charge(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, cost=1.25)
    attempt(conn, agent="codex", cost=1.25)
    settled(conn)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.known_spend_usd == 1.25
    provider = next(p for p in report.providers if p.agent == "codex")
    assert provider.known_spend_usd == 1.25
    assert provider.calls == 1
    assert report.tokens_in == 10
    assert not any("unlogged" in note for note in report.unavailable)


def test_distinct_logged_and_settled_unlogged_calls_are_added_once(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, status="running", cost=0)
    attempt(conn, agent="codex", cost=0.75)
    settled(conn, cost=0.75)
    settled(conn, n=2, cost=1.25)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.known_spend_usd == 2
    provider = next(p for p in report.providers if p.agent == "codex")
    assert provider.known_spend_usd == 2
    assert provider.calls == 1
    assert report.tokens_in is None


@pytest.mark.parametrize("version", [1, 2, 3])
def test_legacy_terminal_total_is_retained_without_adding_overlapping_fees(
    tmp_path: Path, version: int
) -> None:
    path = tmp_path / "db"
    conn = database(path, version)
    task(conn, "legacy", cost=2.5)
    attempt(conn, "legacy", agent="codex", cost=1.25)
    task(conn, "running", status="running", cost=0)
    attempt(conn, "running", agent="claude", cost=0.5)
    conn.close()
    report = TelemetryStats(path, baseline_model_id="claude-opus-5-5", now=lambda: NOW).report()
    assert report.known_spend_usd == 3
    assert sum(p.known_spend_usd for p in report.providers) == 1.75
    assert any("$1.2500 from legacy final task totals" in note for note in report.unavailable)
    assert report.estimated_all_claude_usd is None
    assert report.estimated_cost_avoided_usd is None


def test_settlement_fee_does_not_clear_original_unknown_flags(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, status="running", cost=0, unknown=True)
    attempt(conn, agent="codex", cost=None)
    settled(conn)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.known_spend_usd == 1.25
    assert report.has_unknown_cost is True
    provider = next(p for p in report.providers if p.agent == "codex")
    assert provider.known_spend_usd == 1.25
    assert provider.unknown_cost_calls == 1


def test_conflicting_per_call_fees_fail_safely(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn)
    attempt(conn, agent="codex", cost=1.25)
    settled(conn, cost=1.5)
    conn.close()
    with pytest.raises(StatsDataError, match="Invalid telemetry cost metadata"):
        TelemetryStats(path, now=lambda: NOW).report()
