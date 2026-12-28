"""Exploration headroom is conservative and never changes admission accounting."""

from datetime import UTC, datetime
from pathlib import Path

from agentstack.config import Config
from agentstack.contracts import TaskRecord, TaskSpec, telemetry_schema_sql
from agentstack.director.budget import BudgetGuard
from agentstack.telemetry.db import SqliteTelemetryStore


def test_missing_budget_store_is_noncreating_and_has_full_configured_headroom(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing" / "db"
    guard = BudgetGuard(path, Config().budgets, now=lambda: datetime.now(UTC))
    assert guard.headroom("task", ["codex"], 1.0) == 1.0
    assert not path.parent.exists()


def test_reservation_and_unknown_actual_cost_constrain_exploration(tmp_path: Path) -> None:
    path, config, now = tmp_path / "db", Config(), datetime.now(UTC)
    record = TaskRecord(
        id="task", repo_root=tmp_path, created_at=now, updated_at=now, text_hash="hash", max_usd=1.0
    )
    SqliteTelemetryStore(path).begin(TaskSpec(id="task", text="fix"), record)
    guard = BudgetGuard(path, config.budgets, now=lambda: now)
    ticket = guard.reserve("task", 1, "codex", 0.6, 1.0)
    assert guard.headroom("task", ["codex"], 1.0) <= 0.4 + 1e-9
    guard.settle(ticket, None, started=True)
    assert guard.headroom("task", ["codex"], 1.0) is None


def test_v3_cloud_preview_reads_without_upgrading_or_blocking(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "db"
    historical = telemetry_schema_sql().split("-- M6 provenance-aware")[0]
    with sqlite3.connect(path) as conn:
        conn.executescript(
            historical.replace("PRAGMA user_version = 4;", "PRAGMA user_version = 3;")
        )
    before = path.read_bytes()
    guard = BudgetGuard(path, Config().budgets, now=lambda: datetime.now(UTC))
    assert "codex" in guard.preview("task", {"codex": 0.1}, 1.0).allowed
    assert guard.headroom("task", ["codex"], 1.0) == 1.0
    assert path.read_bytes() == before
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (3,)
