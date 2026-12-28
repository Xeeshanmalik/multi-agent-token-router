"""Synthetic SQLite observations, provenance and atomic learning invariants."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentstack.contracts import (
    AgentName,
    EvidenceKind,
    LearningOutcome,
    telemetry_schema_sql,
)
from agentstack.telemetry.bandit import SqliteBanditStore


def _outcome(
    task_id: str = "task",
    *,
    success: bool | None = True,
    cost: float | None = 0.2,
    evidence: EvidenceKind = "live",
    agent: AgentName = "codex",
) -> LearningOutcome:
    return LearningOutcome(
        task_id=task_id,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        evidence=evidence,
        task_type="bugfix",
        complexity=3,
        agent=agent,
        success=success,
        cost_usd=cost,
    )


def _database(path: Path, *task_ids: str) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(telemetry_schema_sql())
        conn.executemany(
            "INSERT INTO tasks (id,repo_hash,created_at,text_hash,status)"
            " VALUES (?,'repo','2026-12-01T00:00:00Z','hash','passed')",
            [(task_id,) for task_id in task_ids],
        )


def test_construction_and_missing_read_do_not_create_files(tmp_path: Path) -> None:
    path = tmp_path / "absent" / "db"
    store = SqliteBanditStore(path)
    assert store.cells("bugfix", 3) == []
    assert not path.parent.exists()


def test_reads_preserve_source_and_create_no_sidecars(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    store = SqliteBanditStore(path)
    store.record(_outcome())
    before = {item.name: item.read_bytes() for item in tmp_path.iterdir()}
    assert len(store.cells("bugfix", 3)) == 1
    assert {item.name: item.read_bytes() for item in tmp_path.iterdir()} == before


def test_derived_cells_include_labeled_cost_completeness(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "pass", "fail", "unknown")
    store = SqliteBanditStore(path)
    store.record(_outcome("pass", cost=0.0))
    store.record(_outcome("fail", success=False, cost=None))
    store.record(_outcome("unknown", success=None, cost=99.0))
    [cell] = store.cells("bugfix", 3)
    assert (cell.successes, cell.failures, cell.samples) == (1, 1, 2)
    assert (cell.alpha, cell.beta) == (2, 2)
    assert (cell.known_cost_samples, cell.unknown_cost_samples) == (1, 1)
    assert cell.mean_cost_usd == 0.0


@pytest.mark.parametrize("cost", [None, 123.0])
def test_unknown_label_remains_auditable_without_training(
    tmp_path: Path, cost: float | None
) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    store = SqliteBanditStore(path)
    store.record(_outcome(success=None, cost=cost))
    assert store.cells("bugfix", 3) == []
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM adaptive_outcomes").fetchone()[0] == 1


def test_cost_mean_uses_observed_known_costs(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "a", "b")
    store = SqliteBanditStore(path)
    store.record(_outcome("a", cost=0.2))
    store.record(_outcome("b", success=False, cost=0.6))
    [cell] = store.cells("bugfix", 3)
    assert cell.known_cost_samples == 2
    assert cell.known_cost_total_usd == pytest.approx(0.8)
    assert cell.mean_cost_usd == pytest.approx(0.4)


def test_default_reads_only_live_partition(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "live", "fake", "unverified")
    store = SqliteBanditStore(path)
    for evidence in ("live", "fake", "unverified"):
        store.record(_outcome(evidence, evidence=evidence))
    assert store.cells("bugfix", 3)[0].evidence == "live"
    for evidence in ("live", "fake", "unverified"):
        [cell] = store.cells("bugfix", 3, evidence=evidence)
        assert cell.evidence == evidence
        assert cell.samples == 1


def test_cells_do_not_mix_categories_or_complexities(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "a", "b", "c")
    store = SqliteBanditStore(path)
    store.record(_outcome("a"))
    store.record(_outcome("b").model_copy(update={"task_type": "edit"}))
    store.record(_outcome("c").model_copy(update={"complexity": 4}))
    assert store.cells("bugfix", 3)[0].samples == 1


def test_identical_record_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    store = SqliteBanditStore(path)
    store.record(_outcome())
    store.record(_outcome())
    assert store.cells("bugfix", 3)[0].samples == 1


@pytest.mark.parametrize(
    "replacement",
    [
        _outcome(success=False),
        _outcome(cost=None),
        _outcome(evidence="fake"),
        _outcome(agent="claude"),
    ],
)
def test_conflicting_record_is_refused_atomically(
    tmp_path: Path, replacement: LearningOutcome
) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    store = SqliteBanditStore(path)
    store.record(_outcome())
    with pytest.raises(ValueError, match="differently"):
        store.record(replacement)
    [cell] = store.cells("bugfix", 3)
    assert (cell.agent, cell.samples, cell.successes, cell.mean_cost_usd) == ("codex", 1, 1, 0.2)


def test_concurrent_duplicate_recording_trains_once(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "task")

    def record(_: int) -> None:
        SqliteBanditStore(path).record(_outcome())

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(record, range(24)))
    assert SqliteBanditStore(path).cells("bugfix", 3)[0].samples == 1


def test_concurrent_conflicting_recording_keeps_one_outcome(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "task")

    def record(success: bool) -> bool:
        try:
            SqliteBanditStore(path).record(_outcome(success=success))
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = list(pool.map(record, [True, False]))
    assert sum(accepted) == 1
    assert SqliteBanditStore(path).cells("bugfix", 3)[0].samples == 1


def test_missing_parent_task_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path)
    store = SqliteBanditStore(path)
    with pytest.raises(sqlite3.IntegrityError):
        store.record(_outcome())
    assert store.cells("bugfix", 3) == []


@pytest.mark.parametrize("version", [1, 2, 3])
def test_old_schema_reads_are_empty_without_migration(tmp_path: Path, version: int) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {version}")
        conn.execute("CREATE TABLE bandit (alpha REAL)")
        conn.execute("INSERT INTO bandit VALUES (999)")
    before = path.read_bytes()
    assert SqliteBanditStore(path).cells("bugfix", 3) == []
    assert path.read_bytes() == before
    assert sorted(item.name for item in tmp_path.iterdir()) == ["db"]


def test_future_schema_reads_and_writes_are_refused_without_changes(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 5")
    before = path.read_bytes()
    store = SqliteBanditStore(path)
    with pytest.raises(ValueError, match="future"):
        store.cells("bugfix", 3)
    with pytest.raises(RuntimeError, match="future"):
        store.record(_outcome())
    assert path.read_bytes() == before


def test_old_schema_write_uses_shared_migration(tmp_path: Path) -> None:
    path = tmp_path / "db"
    old = telemetry_schema_sql().split("-- M6 provenance-aware")[0]
    with sqlite3.connect(path) as conn:
        conn.executescript(old.replace("PRAGMA user_version = 4;", "PRAGMA user_version = 3;"))
        conn.execute(
            "INSERT INTO tasks (id,repo_hash,created_at,text_hash,status)"
            " VALUES ('task','r','2026-12-01T00:00:00Z','h','passed')"
        )
        conn.execute("INSERT INTO bandit VALUES ('bugfix',3,'codex',99,1,0)")
    store = SqliteBanditStore(path)
    store.record(_outcome())
    assert store.cells("bugfix", 3)[0].samples == 1


@pytest.mark.parametrize(
    ("column", "value"), [("success", 0), ("cost_usd", 4.0), ("payload_json", "{}")]
)
def test_malformed_or_inconsistent_rows_fail_explicitly(
    tmp_path: Path, column: str, value: object
) -> None:
    path = tmp_path / "db"
    _database(path, "task")
    store = SqliteBanditStore(path)
    store.record(_outcome())
    with sqlite3.connect(path) as conn:
        conn.execute(f"UPDATE adaptive_outcomes SET {column} = ?", (value,))  # noqa: S608
    with pytest.raises(ValueError, match=r"columns disagree|validation errors"):
        store.cells("bugfix", 3)


def test_population_limit_rejects_new_rows_but_allows_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db"
    _database(path, "a", "b")
    monkeypatch.setattr("agentstack.telemetry.bandit._MAX_OUTCOMES", 1)
    store = SqliteBanditStore(path)
    store.record(_outcome("a"))
    store.record(_outcome("a"))
    with pytest.raises(ValueError, match="population"):
        store.record(_outcome("b"))


def test_read_limit_fails_without_silent_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db"
    _database(path, "a", "b")
    store = SqliteBanditStore(path)
    store.record(_outcome("a"))
    store.record(_outcome("b"))
    monkeypatch.setattr("agentstack.telemetry.bandit._MAX_OUTCOMES", 1)
    with pytest.raises(ValueError, match="read exceeds"):
        store.cells("bugfix", 3)


def test_updated_future_schema_is_refused_even_after_successful_write(tmp_path: Path) -> None:
    path = tmp_path / "db"
    _database(path, "a", "b")
    store = SqliteBanditStore(path)
    store.record(_outcome("a"))
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 5")
    with pytest.raises(ValueError, match="future"):
        store.record(_outcome("b"))
