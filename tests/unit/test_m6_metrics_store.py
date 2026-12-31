"""Bounded atomic SQLite records and strictly nonwriting M6 reads."""

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from test_m6_metrics_summary import NOW, case, decision, run

from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore
from agentstack.telemetry.db_conn import Database


def seed_task(path: Path, task_id: str = "task") -> None:
    """Create a coordinator-schema task; the metrics store never manufactures it."""
    with Database(path).transaction() as conn:
        conn.execute(
            "INSERT INTO tasks(id,repo_hash,created_at,text_hash,status) VALUES(?,?,?,?,?)",
            (task_id, "b" * 64, NOW.isoformat(), "c" * 64, "passed"),
        )


def test_constructor_and_missing_snapshot_create_nothing(tmp_path: Path) -> None:
    path = tmp_path / "absent" / "telemetry.db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    assert store.snapshot().groups == ()
    assert not path.parent.exists()


def test_decision_requires_an_existing_task_and_never_creates_it(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    with pytest.raises(ValueError, match="existing task"):
        store.record_decision(decision())
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_decision_repeat_is_idempotent_and_conflict_leaves_original(tmp_path: Path) -> None:
    path = tmp_path / "db"
    seed_task(path)
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_decision(decision())
    store.record_decision(decision())
    with pytest.raises(ValueError, match="differently"):
        store.record_decision(decision(proposed_tier=2))
    group = store.snapshot().groups[0]
    assert group.decision_count == group.agreement_count == 1


def test_run_advances_running_to_terminal_and_repeats_idempotently(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db", now=lambda: NOW)
    store.record_run(run())
    store.record_run(run())
    store.record_run(run(status="completed"))
    store.record_run(run(status="completed"))
    assert store.snapshot().groups[0].run_count == 1


@pytest.mark.parametrize(
    "change",
    [
        {"created_at": NOW + timedelta(seconds=1)},
        {"evidence": "live"},
        {"manifest_digest": "c" * 64},
        {"repo_hash": "c" * 64},
        {"total_cases": 9},
    ],
)
def test_run_immutable_fields_cannot_change_on_terminal_transition(
    tmp_path: Path,
    change: dict[str, object],
) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path)
    store.record_run(run())
    with pytest.raises(ValueError, match="differently"):
        store.record_run(run(status="completed", **change))
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT status FROM evaluation_runs").fetchone()[0] == "running"


@pytest.mark.parametrize("status", ["running", "failed", "cancelled", "refused"])
def test_terminal_run_cannot_be_reopened_or_replaced(tmp_path: Path, status: str) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db")
    store.record_run(run(status="completed"))
    with pytest.raises(ValueError, match="differently"):
        store.record_run(run(status=status))


def test_case_requires_parent_run(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db")
    with pytest.raises(ValueError, match="existing run"):
        store.record_case(case())


def test_pure_fake_case_can_omit_task_id(tmp_path: Path) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_run(run())
    store.record_case(case())
    assert store.snapshot().groups[0].case_count == 1
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_case_with_task_id_requires_existing_task(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db")
    store.record_run(run())
    with pytest.raises(ValueError, match="existing referenced task"):
        store.record_case(case(task_id="missing"))


def test_case_repeat_is_idempotent_and_conflict_does_not_replace_receipt(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db", now=lambda: NOW)
    store.record_run(run())
    store.record_case(case(known_cost_usd=1.0))
    store.record_case(case(known_cost_usd=1.0))
    with pytest.raises(ValueError, match="differently"):
        store.record_case(case(known_cost_usd=2.0))
    assert store.snapshot().groups[0].known_spend_usd == 1.0


def test_case_evidence_must_match_parent(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db")
    store.record_run(run())
    with pytest.raises(ValueError, match="matching existing run"):
        store.record_case(case(evidence="live"))


def test_case_count_cannot_exceed_declared_run_size(tmp_path: Path) -> None:
    store = SqliteAdaptiveMetricsStore(tmp_path / "db", now=lambda: NOW)
    store.record_run(run(total_cases=1))
    store.record_case(case("one"))
    with pytest.raises(ValueError, match="run size"):
        store.record_case(case("two"))
    assert store.snapshot().groups[0].case_count == 1


@pytest.mark.parametrize("version", [0, 1, 2, 3])
def test_old_schema_read_is_empty_and_does_not_migrate(tmp_path: Path, version: int) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version={version}")
    before = path.read_bytes()
    assert SqliteAdaptiveMetricsStore(path, now=lambda: NOW).snapshot().groups == ()
    assert path.read_bytes() == before
    assert sorted(item.name for item in tmp_path.iterdir()) == ["db"]


def test_future_schema_read_is_refused_without_mutation(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=5")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="invalid or unavailable"):
        SqliteAdaptiveMetricsStore(path, now=lambda: NOW).snapshot()
    assert path.read_bytes() == before


def test_snapshot_window_selects_run_with_all_its_receipts(tmp_path: Path) -> None:
    path = tmp_path / "db"
    seed_task(path)
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_decision(decision(created_at=NOW - timedelta(days=8)))
    store.record_run(run())
    store.record_case(case())
    report = store.snapshot("7d")
    assert report.since == "7d"
    assert report.groups[0].decision_count == 0
    assert report.groups[0].case_count == 1


@pytest.mark.parametrize("window", ["all", "0d", "-1h", "7w", "1d\n", "100000d"])
def test_invalid_windows_are_refused_without_creating_db(tmp_path: Path, window: str) -> None:
    path = tmp_path / "db"
    with pytest.raises(ValueError, match="window"):
        SqliteAdaptiveMetricsStore(path).snapshot(window)
    assert not path.exists()


def test_naive_clock_is_refused_without_creating_db(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        SqliteAdaptiveMetricsStore(tmp_path / "db", now=lambda: NOW.replace(tzinfo=None)).snapshot()


@pytest.mark.parametrize("corruption", ["column", "shape", "oversize", "unknown-field"])
def test_corrupt_metadata_is_refused_even_outside_requested_window(
    tmp_path: Path,
    corruption: str,
) -> None:
    path = tmp_path / "db"
    seed_task(path)
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_decision(decision(created_at=NOW - timedelta(days=30)))
    with sqlite3.connect(path) as conn:
        if corruption == "column":
            conn.execute("UPDATE adaptive_decisions SET evidence='live'")
        else:
            payload = "[]" if corruption == "shape" else "x" * 16385
            if corruption == "unknown-field":
                payload = json.dumps(decision().model_dump(mode="json") | {"task_text": "private"})
            conn.execute("UPDATE adaptive_decisions SET payload_json=?", (payload,))
    with pytest.raises(ValueError, match="invalid or unavailable"):
        store.snapshot("1h")


def test_read_population_limit_fails_instead_of_returning_partial_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_run(run("one"))
    store.record_run(run("two"))
    monkeypatch.setattr("agentstack.telemetry.adaptive_metrics.MAX_ROWS", 1)
    with pytest.raises(ValueError, match="invalid or unavailable"):
        store.snapshot()


def test_write_population_limit_refuses_new_identity_but_allows_exact_repeat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path)
    monkeypatch.setattr("agentstack.telemetry.adaptive_metrics.MAX_ROWS", 1)
    store.record_run(run("one"))
    store.record_run(run("one"))
    with pytest.raises(ValueError, match="write limit"):
        store.record_run(run("two"))


def test_bypassed_record_is_revalidated_before_db_creation(tmp_path: Path) -> None:
    path = tmp_path / "db"
    malformed = run().model_copy(update={"total_cases": 101})
    with pytest.raises(ValueError, match="Invalid adaptive"):
        SqliteAdaptiveMetricsStore(path).record_run(malformed)
    assert not path.exists()


@pytest.mark.parametrize("table", ["evaluation_runs", "evaluation_cases"])
@pytest.mark.parametrize("kind", ["payload", "columns"])
def test_run_and_case_corruption_fail_closed_without_exposing_payload(
    tmp_path: Path,
    table: str,
    kind: str,
) -> None:
    path = tmp_path / "db"
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    store.record_run(run())
    store.record_case(case())
    statements = {
        ("evaluation_runs", "payload"): "UPDATE evaluation_runs SET payload_json=?",
        ("evaluation_cases", "payload"): "UPDATE evaluation_cases SET payload_json=?",
        ("evaluation_runs", "columns"): "UPDATE evaluation_runs SET repo_hash=?",
        ("evaluation_cases", "columns"): "UPDATE evaluation_cases SET task_id=?",
    }
    private_payload = "/private/location/hidden-output"
    with sqlite3.connect(path) as conn:
        conn.execute(statements[table, kind], (private_payload,))
    with pytest.raises(ValueError, match="invalid or unavailable") as caught:
        store.snapshot()
    assert private_payload not in str(caught.value)


@pytest.mark.parametrize("receipt_kind", ["decision", "case"])
def test_orphan_task_reference_is_corruption(tmp_path: Path, receipt_kind: str) -> None:
    path = tmp_path / "db"
    seed_task(path)
    store = SqliteAdaptiveMetricsStore(path, now=lambda: NOW)
    if receipt_kind == "decision":
        store.record_decision(decision())
    else:
        store.record_run(run())
        store.record_case(case(task_id="task"))
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM tasks")
    with pytest.raises(ValueError, match="invalid or unavailable"):
        store.snapshot()
