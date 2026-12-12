"""M4 measurement migration, immutable observations and read-only honest stats."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentstack.cli import app
from agentstack.contracts import (
    ContextConflictError,
    ContextMeasurement,
    ExecutionIdentity,
    TaskRecord,
    TaskSpec,
    TokenUsage,
)
from agentstack.director import runtime
from agentstack.telemetry.context_measurements import SqliteContextMeasurementStore
from agentstack.telemetry.db import SqliteTelemetryStore
from agentstack.telemetry.migrations import migrate_telemetry

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def observation(task_id: str = "base", mode: str = "baseline") -> ContextMeasurement:
    """Create fake metadata with known counts and no task/brief/transcript text."""
    return ContextMeasurement(
        experiment_id="experiment",
        sample_id="sample",
        task_id=task_id,
        mode=mode,
        evidence="fake",
        created_at=NOW,
        repo_hash="1" * 64,
        base_commit="2" * 40,
        task_hash="3" * 64,
        configuration_hash="4" * 64,
        execution=[
            ExecutionIdentity(
                agent="local", role="worker", tier=1, model_id="fake-model", cli_version="fake-v1"
            )
        ],
        provider_usage=TokenUsage(input_tokens=100, output_tokens=20, method="reported"),
        packing_usage=TokenUsage(input_tokens=0, output_tokens=0, method="no_calls"),
        completed=True,
        passed=True,
    )


def insert(db: Path, record: ContextMeasurement) -> None:
    """Create the real parent task before recording its FK-bound observation."""
    task = TaskSpec(id=record.task_id, text="private task text")
    SqliteTelemetryStore(db).begin(
        task,
        TaskRecord(
            id=task.id,
            repo_root=db.parent,
            created_at=NOW,
            updated_at=NOW,
            text_hash=record.task_hash,
            max_usd=0,
        ),
    )
    SqliteContextMeasurementStore(db).put(record)


def test_read_missing_db_creates_nothing(tmp_path: Path) -> None:
    path = tmp_path / "missing/db"
    assert SqliteContextMeasurementStore(path).list(since=NOW) == []
    assert not path.parent.exists()


def test_v2_read_does_not_migrate_then_write_upgrades(tmp_path: Path) -> None:
    path = tmp_path / "db"
    with sqlite3.connect(path) as db:
        db.executescript((Path(__file__).parents[1] / "fixtures/telemetry_v1.sql").read_text())
        db.executescript(
            (Path(__file__).parents[2] / "src/agentstack/telemetry/migration_002.sql").read_text()
        )
    before = path.read_bytes()
    assert SqliteContextMeasurementStore(path).list(since=NOW) == []
    assert path.read_bytes() == before
    insert(path, observation())
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM context_measurements").fetchone() == (1,)


def test_observation_idempotent_and_conflicting_replace_refused(tmp_path: Path) -> None:
    db = tmp_path / "db"
    record = observation()
    insert(db, record)
    store = SqliteContextMeasurementStore(db)
    store.put(record)
    with pytest.raises(ContextConflictError):
        store.put(record.model_copy(update={"passed": False}))
    assert store.list(since=NOW) == [record]


def test_distinct_duplicate_samples_remain_visible(tmp_path: Path) -> None:
    db = tmp_path / "db"
    insert(db, observation())
    insert(db, observation("duplicate"))
    assert len(SqliteContextMeasurementStore(db).list(since=NOW)) == 2


@pytest.mark.parametrize("tamper", ["payload", "columns"])
def test_corrupt_observations_raise(tmp_path: Path, tamper: str) -> None:
    path = tmp_path / "db"
    insert(path, observation())
    with sqlite3.connect(path) as db:
        if tamper == "payload":
            db.execute("UPDATE context_measurements SET payload_json='{}'")
        else:
            db.execute("UPDATE context_measurements SET sample_id='different'")
    with pytest.raises(ValueError, match=r"invalid context|disagree"):
        SqliteContextMeasurementStore(path).list(since=NOW)


def test_measurement_requires_existing_task(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        SqliteContextMeasurementStore(tmp_path / "db").put(observation())


def test_stats_missing_db_never_constructs_runtime_or_creates_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "GLOBAL_DIR", tmp_path / "global")

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("stats constructed runtime")

    monkeypatch.setattr(runtime, "build_runtime", forbidden)
    result = CliRunner().invoke(app, ["stats", "--since", "24h"])
    assert result.exit_code == 0, result.output
    assert "No live comparison" in result.output
    assert not (tmp_path / "global").exists()


def test_stats_labels_fake_missing_pairs_without_aggregate_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentstack.commands.stats import show

    db = tmp_path / "db"
    insert(db, observation())
    lines: list[str] = []
    monkeypatch.setattr(
        "agentstack.commands.stats.typer.echo", lambda text, **kw: lines.append(text)
    )
    show("7d", db, now=NOW)
    output = "\n".join(lines)
    assert "[fake]" in output
    assert "missing_brief" in output
    assert "Aggregate totals/savings unavailable" in output
    assert "private task text" not in output


def test_window_filters_aware_times(tmp_path: Path) -> None:
    db = tmp_path / "db"
    insert(db, observation())
    store = SqliteContextMeasurementStore(db)
    assert store.list(since=NOW + timedelta(seconds=1)) == []
    with pytest.raises(ValueError, match="aware"):
        store.list(since=NOW.replace(tzinfo=None))


def test_clean_wal_database_read_does_not_create_sidecars(tmp_path: Path) -> None:
    path = tmp_path / "db"
    insert(path, observation())
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert len(SqliteContextMeasurementStore(path).list(since=NOW)) == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_read_sees_committed_wal_without_mutating_source(tmp_path: Path) -> None:
    path = tmp_path / "db"
    insert(path, observation())
    keeper = sqlite3.connect(path)
    try:
        keeper.execute("PRAGMA wal_autocheckpoint=0")
        keeper.execute("SELECT * FROM tasks").fetchall()
        insert(path, observation("second"))
        assert Path(str(path) + "-wal").stat().st_size > 0
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
        assert len(SqliteContextMeasurementStore(path).list(since=NOW)) == 2
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        keeper.close()


def test_stats_validation_error_does_not_echo_private_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    path = tmp_path / "telemetry.db"
    record = observation()
    insert(path, record)
    payload = json.loads(record.model_dump_json())
    payload["prompt"] = "PRIVATE-PROMPT-TEXT-DO-NOT-DISPLAY"
    with sqlite3.connect(path) as db:
        db.execute("UPDATE context_measurements SET payload_json=?", (json.dumps(payload),))
    monkeypatch.setattr(runtime, "GLOBAL_DIR", tmp_path)
    result = CliRunner().invoke(app, ["stats"])
    assert result.exit_code == 1
    assert "PRIVATE-PROMPT-TEXT-DO-NOT-DISPLAY" not in result.output
    assert "invalid context measurement" in result.output


def test_migration_v2_failure_rolls_back_to_v2(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "db")
    db.executescript((Path(__file__).parents[1] / "fixtures/telemetry_v1.sql").read_text())
    db.executescript(
        (Path(__file__).parents[2] / "src/agentstack/telemetry/migration_002.sql").read_text()
    )
    db.execute("CREATE TABLE context_measurements (conflict TEXT)")
    with pytest.raises(sqlite3.OperationalError):
        migrate_telemetry(db)
    assert db.execute("PRAGMA user_version").fetchone() == (2,)
    assert db.execute("PRAGMA table_info(context_measurements)").fetchone()[1] == "conflict"
    db.close()
