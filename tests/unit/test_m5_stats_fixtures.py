"""Temporary SQLite-only fixtures for B3 stats tests."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from agentstack.contracts import (
    ContextMeasurement,
    ExecutionIdentity,
    TokenUsage,
    telemetry_schema_sql,
)

NOW = datetime(2026, 12, 12, 10, tzinfo=UTC)


def database(path: Path, version: int = 3) -> sqlite3.Connection:
    """Create the requested historical layout for read-only compatibility checks."""
    conn = sqlite3.connect(path)
    if version == 3:
        historical = telemetry_schema_sql().split("-- M6 provenance-aware")[0]
        conn.executescript(
            historical.replace("PRAGMA user_version = 4;", "PRAGMA user_version = 3;")
        )
    elif version == 4:
        conn.executescript(telemetry_schema_sql())
    else:
        base = Path(__file__).parents[1] / "fixtures/telemetry_v1.sql"
        conn.executescript(base.read_text())
        if version == 2:
            migration = Path(__file__).parents[2] / "src/agentstack/telemetry/migration_002.sql"
            conn.executescript(migration.read_text())
    return conn


def task(
    conn: sqlite3.Connection,
    ident: str = "task",
    *,
    created: datetime = NOW,
    status: str = "passed",
    cost: float = 0.0,
    escalations: int = 0,
    unknown: bool = False,
) -> None:
    """Insert only explicit known scalar observations."""
    conn.execute(
        "INSERT INTO tasks (id,repo_hash,created_at,text_hash,status,total_cost_usd,"
        "escalations) VALUES (?, 'repo', ?, 'hash', ?, ?, ?)",
        (ident, created.isoformat(), status, cost, escalations),
    )
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
        conn.execute(
            "UPDATE tasks SET cost_unknown=?,task_text='PRIVATE-TASK-TEXT' WHERE id=?",
            (int(unknown), ident),
        )
    conn.commit()


def attempt(
    conn: sqlite3.Connection,
    ident: str = "task",
    *,
    n: int = 1,
    agent: str = "local",
    tin: int | None = 10,
    tout: int | None = 5,
    cost: float | None = 0.0,
) -> None:
    """Insert reported token/cost metadata without summaries or transcripts."""
    conn.execute(
        "INSERT INTO attempts (task_id,n,agent,tier,readonly,tokens_in,tokens_out,"
        "cost_usd,duration_s,ok) VALUES (?, ?, ?, 1, 1, ?, ?, ?, 1, 1)",
        (ident, n, agent, tin, tout, cost),
    )
    conn.commit()


def measurement(
    conn: sqlite3.Connection, ident: str, mode: str, *, experiment: str = "fake"
) -> None:
    """Add a complete fake M4 observation, with explicit no-call packing overhead."""
    record = ContextMeasurement(
        experiment_id=experiment,
        sample_id="one",
        task_id=ident,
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
        provider_usage=TokenUsage(
            input_tokens=100 if mode == "baseline" else 50, output_tokens=10, method="reported"
        ),
        packing_usage=TokenUsage(input_tokens=0, output_tokens=0, method="no_calls"),
        completed=True,
        passed=True,
    )
    conn.execute(
        "INSERT INTO context_measurements VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ident, experiment, "one", mode, "fake", NOW.isoformat(), record.model_dump_json()),
    )
    conn.commit()
