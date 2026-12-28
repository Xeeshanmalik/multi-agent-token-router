"""Synthetic end-to-end receipts, concurrent writes and source snapshot privacy."""

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentstack.contracts import AdaptiveObservation, GoldenCaseResult, GoldenRunRecord
from agentstack.reporting.adaptive_render import render_adaptive
from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore
from agentstack.telemetry.db_conn import Database

NOW = datetime(2026, 12, 28, tzinfo=UTC)


def _run() -> GoldenRunRecord:
    return GoldenRunRecord(
        run_id="fake-batch",
        created_at=NOW,
        evidence="fake",
        manifest_digest="a" * 64,
        repo_hash="b" * 64,
        status="running",
        total_cases=10,
    )


def _case(index: int, **changes: object) -> GoldenCaseResult:
    values: dict[str, object] = {
        "run_id": "fake-batch",
        "case_id": f"case-{index}",
        "evidence": "fake",
        "status": "passed",
        "executed": True,
        "initial_tier": 1,
        "cheapest_tier": 1,
        "verified_pass": True,
        "known_cost_usd": 0.1,
        "tokens_in": 10,
        "tokens_out": 5,
    }
    return GoldenCaseResult.model_validate(values | changes)


def _source_bytes(directory: Path) -> dict[str, tuple[str, int]]:
    return {
        path.name: (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in directory.iterdir()
    }


def test_ten_case_fake_batch_retains_failures_unknowns_and_separate_live_decisions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    with Database(path).transaction() as conn:
        conn.execute(
            "INSERT INTO tasks(id,repo_hash,created_at,text_hash,status,task_text) "
            "VALUES(?,?,?,?,?,?)",
            ("private-task", "b" * 64, NOW.isoformat(), "c" * 64, "passed", "PRIVATE TEXT"),
        )
    store.record_decision(
        AdaptiveObservation(
            task_id="private-task",
            created_at=NOW,
            evidence="live",
            baseline_agent="codex",
            baseline_tier=2,
            proposed_agent="local",
            proposed_tier=1,
            eligible=True,
            shadow=True,
            applied=False,
            explored=False,
            routing_duration_s=0.02,
            estimated_baseline_cost_usd=0.1,
            estimated_shadow_cost_usd=0.0,
        )
    )
    store.record_run(_run())
    receipts = [
        _case(0),
        _case(1),
        _case(2),
        _case(3, status="failed", verified_pass=False, initial_tier=2),
        _case(4, status="failed", verified_pass=False, initial_tier=0),
        _case(
            5,
            status="error",
            verified_pass=None,
            initial_tier=None,
            has_unknown_cost=True,
            tokens_in=None,
        ),
        *[
            _case(
                index,
                status="skipped",
                executed=False,
                verified_pass=None,
                initial_tier=None,
                known_cost_usd=0.0,
                tokens_in=None,
                tokens_out=None,
            )
            for index in range(6, 10)
        ],
    ]
    for receipt in receipts:
        store.record_case(receipt)
    store.record_run(_run().model_copy(update={"status": "completed"}))
    report = store.snapshot()
    fake, live = report.groups
    assert (fake.case_count, fake.executed_count, fake.routed_count) == (10, 6, 5)
    assert (fake.routing_correct_count, fake.over_routed_count, fake.under_routed_count) == (
        3,
        1,
        1,
    )
    assert fake.routing_accuracy == 0.6
    assert (fake.passed_count, fake.verified_count, fake.pass_rate) == (3, 5, 0.6)
    assert fake.known_spend_usd == pytest.approx(0.6)
    assert fake.has_unknown_cost
    assert fake.tokens_in is None
    assert fake.tokens_out == 30
    assert live.decision_count == 1
    assert live.case_count == 0
    assert live.estimated_cost_delta_usd == 0.1
    assert fake.estimated_cost_delta_usd is None
    exported = render_adaptive(report) + report.model_dump_json()
    assert "PRIVATE TEXT" not in exported
    assert "private-task" not in exported
    assert "fake-batch" not in exported
    assert str(path) not in exported


def test_snapshot_sees_committed_wal_without_changing_source_db_or_sidecars(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_run(_run())
    writer = sqlite3.connect(path, isolation_level=None)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        store.record_case(_case(0))
        assert Path(str(path) + "-wal").stat().st_size > 0
        before = _source_bytes(tmp_path)
        assert store.snapshot().groups[0].case_count == 1
        assert store.snapshot().groups[0].known_spend_usd == 0.1
        assert _source_bytes(tmp_path) == before
    finally:
        writer.close()


def test_concurrent_conflicting_case_writes_leave_exactly_one_truthful_receipt(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db"
    SqliteAdaptiveMetricsStore(path).record_run(_run())

    def attempt(cost: float) -> bool:
        try:
            SqliteAdaptiveMetricsStore(path).record_case(_case(0, known_cost_usd=cost))
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = list(pool.map(attempt, [1.0, 2.0]))
    assert sorted(accepted) == [False, True]
    group = SqliteAdaptiveMetricsStore(path, now=lambda: NOW).snapshot().groups[0]
    assert group.case_count == 1
    assert group.known_spend_usd in (1.0, 2.0)


def test_orphan_case_corruption_refuses_entire_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_run(_run())
    store.record_case(_case(0))
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM evaluation_runs")
    with pytest.raises(ValueError, match="invalid or unavailable"):
        store.snapshot()


def test_missing_v4_tables_refuse_instead_of_reporting_empty_data(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=4")
    with pytest.raises(ValueError, match="invalid or unavailable"):
        SqliteAdaptiveMetricsStore(path, now=lambda: NOW).snapshot()
