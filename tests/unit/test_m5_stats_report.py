"""Truthful stats arithmetic, historical layouts and metadata-only rendering."""

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from test_m5_stats_fixtures import NOW, attempt, database, measurement, task

from agentstack.reporting.stats import TelemetryStats, render_stats
from agentstack.reporting.stats_data import StatsDataError


def test_missing_database_creates_no_parent_or_files(tmp_path: Path) -> None:
    db = tmp_path / "missing/db"
    service = TelemetryStats(db, now=lambda: NOW)
    assert not db.parent.exists()
    report = service.report()
    assert report.task_count == 0
    assert report.tokens_in == 0
    assert report.local_share is None
    assert report.cost_per_solved_usd is None
    assert not db.parent.exists()


@pytest.mark.parametrize("version", [1, 2, 3])
def test_legacy_reads_preserve_bytes_version_and_sidecars(tmp_path: Path, version: int) -> None:
    path = tmp_path / "db"
    conn = database(path, version)
    task(conn)
    attempt(conn)
    conn.close()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.task_count == 1
    assert report.solved_count == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_known_aggregates_include_reviews_and_all_selected_task_attempts(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, "one", cost=0.5)
    task(conn, "two", status="merged", cost=0.8, escalations=1)
    task(conn, "failed", status="failed", cost=0.2)
    task(conn, "old", created=NOW - timedelta(days=8), cost=99)
    attempt(conn, "one")
    attempt(conn, "one", n=2, agent="codex", tin=20, tout=7, cost=0.5)
    attempt(conn, "two", agent="claude", tin=30, tout=8, cost=0.8)
    attempt(conn, "failed", agent="google", tin=40, tout=9, cost=0.2)
    attempt(conn, "old", tin=900, cost=99)
    conn.close()
    report = TelemetryStats(path, budgets={"codex": 10}, now=lambda: NOW).report()
    assert (report.task_count, report.solved_count, report.attempt_count) == (3, 2, 4)
    assert report.known_spend_usd == pytest.approx(1.5)
    assert report.cost_per_solved_usd == pytest.approx(0.75)
    assert report.local_share == 0.25
    assert report.escalation_rate == pytest.approx(1 / 3)
    assert (report.tokens_in, report.tokens_out) == (100, 29)
    codex = next(p for p in report.providers if p.agent == "codex")
    assert codex.daily_budget_usd == 10
    assert "configured daily limit USD=10" in render_stats(report)
    assert "PRIVATE-TASK-TEXT" not in report.model_dump_json()


def test_partial_token_and_cost_counts_stay_unknown(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, cost=0.1)
    attempt(conn, agent="codex", tin=11, tout=None, cost=None)
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.tokens_in == 11
    assert report.tokens_out is None
    assert report.has_unknown_cost is True
    assert report.cost_per_solved_usd is None
    assert "partial; additional cost unknown" in render_stats(report)


@pytest.mark.parametrize(
    ("status", "agent", "unknown"),
    [("reserved", "codex", True), ("unknown", "codex", True), ("settled", "local", False)],
)
def test_unlogged_admissions_prevent_invented_zero_usage(
    tmp_path: Path, status: str, agent: str, unknown: bool
) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn)
    conn.execute(
        "INSERT INTO budget_reservations (id,task_id,n,agent,role,day,hour,reserved_usd,"
        "actual_usd,status,started,created_at) VALUES ('r','task',1,?,'worker','2026-12-12',"
        "10,0,?,?,1,?)",
        (agent, 0 if status == "settled" else None, status, NOW.isoformat()),
    )
    conn.commit()
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.tokens_in is None
    assert report.tokens_out is None
    assert report.has_unknown_cost is unknown


@pytest.mark.parametrize(
    ("model", "available"),
    [(None, False), ("default", False), ("gpt-6.2-sol", False), ("claude-opus-5-5", True)],
)
def test_all_claude_estimate_requires_explicit_exact_claude_model(
    tmp_path: Path, model: str | None, available: bool
) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, cost=2)
    attempt(conn, tin=1000, tout=1000, cost=2)
    conn.close()
    report = TelemetryStats(path, baseline_model_id=model, now=lambda: NOW).report()
    assert (report.estimated_all_claude_usd is not None) is available
    if available:
        assert report.estimated_all_claude_usd == pytest.approx(0.024)
        assert report.estimated_cost_avoided_usd == pytest.approx(-1.976)
    else:
        assert report.estimated_cost_avoided_usd is None


def test_unrecorded_adaptive_and_latency_metrics_not_guessed(tmp_path: Path) -> None:
    report = TelemetryStats(tmp_path / "missing", now=lambda: NOW).report()
    assert report.routing_accuracy is None
    assert report.over_routing_rate is None
    assert report.l2_l3_agreement is None
    assert report.routing_latency_p50_s is None
    assert report.routing_latency_p95_s is None
    assert "M6" in render_stats(report)


def test_comparisons_preserve_m4_fake_labels_and_exact_totals(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn, "base")
    task(conn, "brief")
    measurement(conn, "base", "baseline")
    measurement(conn, "brief", "brief")
    conn.close()
    report = TelemetryStats(path, now=lambda: NOW).report()
    assert report.comparisons[0].saved_tokens == 50
    output = render_stats(report)
    assert "Experiment fake [fake]" in output
    assert "saved=+50" in output
    assert "No live comparison is recorded" in output
    assert "complete data, not milestone acceptance" in output


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE tasks SET created_at='PRIVATE-INVALID-TIME'",
        "UPDATE tasks SET status='PRIVATE-INVALID-STATUS'",
        "UPDATE attempts SET tokens_in=-1",
        "UPDATE attempts SET agent='PRIVATE-INVALID-AGENT'",
    ],
)
def test_corruption_fails_without_echoing_inputs(tmp_path: Path, sql: str) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn)
    attempt(conn)
    conn.execute(sql)
    conn.commit()
    conn.close()
    with pytest.raises(StatsDataError, match="Invalid telemetry metadata") as error:
        TelemetryStats(path, now=lambda: NOW).report()
    assert "PRIVATE" not in str(error.value)


def test_corrupt_measurement_does_not_hide_missing_pairs_or_echo_payload(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    task(conn)
    measurement(conn, "task", "baseline")
    conn.execute('UPDATE context_measurements SET payload_json=\'{"prompt":"PRIVATE-PROMPT"}\'')
    conn.commit()
    conn.close()
    with pytest.raises(StatsDataError, match="Invalid context measurement") as error:
        TelemetryStats(path, now=lambda: NOW).report()
    assert "PRIVATE-PROMPT" not in str(error.value)


@pytest.mark.parametrize("since", ["0d", "-1h", "7D", "1.5d", "1w", "999999d", "1d;echo x"])
def test_bad_windows_are_rejected_without_database_creation(tmp_path: Path, since: str) -> None:
    path = tmp_path / "missing/db"
    with pytest.raises(ValueError, match="window must"):
        TelemetryStats(path).report(since)
    assert not path.parent.exists()


def test_future_schema_is_not_downgraded(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=99")
    before = path.read_bytes()
    with pytest.raises(StatsDataError, match="Unsupported"):
        TelemetryStats(path).report()
    assert path.read_bytes() == before


def test_empty_database_read_does_not_initialize_it(tmp_path: Path) -> None:
    path = tmp_path / "db"
    sqlite3.connect(path).close()
    before = path.read_bytes()
    assert TelemetryStats(path, now=lambda: NOW).report().task_count == 0
    assert path.read_bytes() == before


def test_committed_wal_is_visible_without_touching_original_sidecars(tmp_path: Path) -> None:
    path = tmp_path / "db"
    conn = database(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    task(conn, cost=0.5)
    attempt(conn, cost=0.5)
    try:
        assert Path(str(path) + "-wal").stat().st_size > 0
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
        report = TelemetryStats(path, now=lambda: NOW).report()
        assert report.known_spend_usd == 0.5
        assert report.tokens_in == 10
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        conn.close()
