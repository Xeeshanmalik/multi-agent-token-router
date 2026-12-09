"""Coordinator-owned v1 data preservation, atomicity and v2 schema compatibility."""

import sqlite3
from pathlib import Path

import pytest

from agentstack.contracts import TELEMETRY_SCHEMA_VERSION
from agentstack.telemetry.migrations import MigrationError, migrate_telemetry

V1 = Path(__file__).parents[1] / "fixtures" / "telemetry_v1.sql"


def _v1() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(V1.read_text())
    conn.execute(
        "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status) "
        "VALUES ('old', 'repo', '2026-12-09T00:00:00Z', 'digest', 'passed')"
    )
    conn.execute(
        "INSERT INTO attempts (task_id,n,agent,tier,readonly,duration_s,ok) "
        "VALUES ('old',1,'codex',2,0,1,1)"
    )
    conn.commit()
    return conn


def test_v1_migration_preserves_existing_task_and_attempt() -> None:
    conn = _v1()
    migrate_telemetry(conn)
    assert conn.execute("SELECT id,status,task_text,cost_unknown FROM tasks").fetchone() == (
        "old",
        "passed",
        None,
        1,
    )
    assert conn.execute("SELECT task_id,role,worker_status FROM attempts").fetchone() == (
        "old",
        "worker",
        None,
    )
    assert conn.execute("PRAGMA user_version").fetchone()[0] == TELEMETRY_SCHEMA_VERSION


def test_migration_is_idempotent() -> None:
    conn = _v1()
    migrate_telemetry(conn)
    migrate_telemetry(conn)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_known_legacy_cost_is_not_marked_unknown() -> None:
    conn = _v1()
    conn.execute("UPDATE attempts SET cost_usd=0.05")
    conn.commit()
    migrate_telemetry(conn)
    assert conn.execute("SELECT cost_unknown FROM tasks").fetchone()[0] == 0
    assert conn.execute("SELECT cost_usd FROM attempts").fetchone()[0] == 0.05


def test_fresh_and_upgraded_schemas_have_same_columns() -> None:
    fresh, upgraded = sqlite3.connect(":memory:"), _v1()
    migrate_telemetry(fresh)
    migrate_telemetry(upgraded)
    for table in ("tasks", "attempts", "budget_reservations", "budget_ledger"):
        assert (
            fresh.execute(f"PRAGMA table_info({table})").fetchall()
            == upgraded.execute(f"PRAGMA table_info({table})").fetchall()
        )


def test_failed_migration_rolls_back_schema_and_version() -> None:
    conn = _v1()
    conn.execute("ALTER TABLE tasks ADD COLUMN max_usd REAL")
    conn.commit()
    with pytest.raises(sqlite3.OperationalError):
        migrate_telemetry(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "cost_unknown" not in {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}


def test_future_schema_is_not_downgraded() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA user_version=99")
    with pytest.raises(MigrationError, match="future"):
        migrate_telemetry(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 99


def test_migration_does_not_commit_a_callers_transaction() -> None:
    conn = _v1()
    conn.execute("UPDATE tasks SET status='failed'")
    with pytest.raises(MigrationError, match="caller-owned"):
        migrate_telemetry(conn)
    conn.rollback()
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "passed"


def test_file_database_enables_wal_and_foreign_keys(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "telemetry.db")
    migrate_telemetry(conn)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO budget_reservations "
            "(id,task_id,n,agent,role,day,hour,reserved_usd,created_at) "
            "VALUES ('r','missing',1,'codex','worker','2026-12-09',1,0.5,'now')"
        )
