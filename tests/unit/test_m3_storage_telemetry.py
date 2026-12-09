"""SqliteTelemetryStore: privacy defaults, migration use, truthful costs and history windows."""

import sqlite3
from pathlib import Path

import pytest
from test_m3_storage_factories import make_attempt, make_decision, make_record, make_task

from agentstack.contracts import TaskStatus
from agentstack.telemetry.db import SqliteTelemetryStore

V1 = Path(__file__).parents[1] / "fixtures" / "telemetry_v1.sql"
ORIGINAL_TEXT = "ORIGINAL-TASK-TEXT-123"


def _store(tmp_path: Path, *, store_text: bool = False) -> SqliteTelemetryStore:
    return SqliteTelemetryStore(tmp_path / "t.db", store_text=store_text)


def _db(tmp_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(tmp_path / "t.db")


def _dump(tmp_path: Path) -> str:
    return "\n".join(_db(tmp_path).iterdump())


def test_constructor_and_history_create_no_file(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.category_history(None, 10) == []
    assert not (tmp_path / "t.db").exists()


def test_default_telemetry_never_stores_task_text(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record())
    store.record_decision(make_decision())
    store.record_attempt(make_attempt())
    store.finish(make_record(status=TaskStatus.PASSED))
    assert ORIGINAL_TEXT not in _dump(tmp_path)
    assert _db(tmp_path).execute("SELECT task_text FROM tasks").fetchone() == (None,)


def test_store_text_opt_in_uses_only_the_designated_column(tmp_path: Path) -> None:
    store = _store(tmp_path, store_text=True)
    store.begin(make_task(), make_record())
    store.record_decision(make_decision())
    store.record_attempt(make_attempt())
    store.finish(make_record(status=TaskStatus.PASSED))
    conn = _db(tmp_path)
    assert conn.execute("SELECT task_text FROM tasks").fetchone() == (ORIGINAL_TEXT,)
    holders = [
        table
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        for row in conn.execute(f"SELECT * FROM {table}")  # noqa: S608
        if table != "tasks" and ORIGINAL_TEXT in str(row)
    ]
    assert holders == []


def test_text_survives_restart_and_later_default_begin_does_not_erase_or_add(
    tmp_path: Path,
) -> None:
    _store(tmp_path, store_text=True).begin(make_task(), make_record())
    _store(tmp_path).begin(make_task(), make_record(status=TaskStatus.RUNNING))
    row = _db(tmp_path).execute("SELECT task_text, status FROM tasks").fetchone()
    assert row == (ORIGINAL_TEXT, "running")


def test_uses_wal_foreign_keys_and_schema_v2(tmp_path: Path) -> None:
    _store(tmp_path).begin(make_task(), make_record())
    conn = _db(tmp_path)
    assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    conn.execute("PRAGMA foreign_keys=ON")
    orphan = (
        "INSERT INTO attempts (task_id,n,agent,tier,readonly,duration_s,ok)"
        " VALUES ('missing',1,'codex',2,0,1,1)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(orphan)


def test_opens_a_v1_database_through_the_coordinator_migration(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.executescript(V1.read_text())
    conn.execute(
        "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status)"
        " VALUES ('old', 'r', '2026-12-01T00:00:00+00:00', 'd', 'passed')"
    )
    conn.commit()
    conn.close()
    _store(tmp_path).begin(make_task(), make_record())
    rows = _db(tmp_path).execute("SELECT id FROM tasks ORDER BY id").fetchall()
    assert rows == [("old",), ("t1",)]


def test_known_and_unknown_costs_are_recorded_truthfully(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record())
    store.record_attempt(make_attempt(n=1, cost=0.25))
    store.record_attempt(make_attempt(n=2, cost=None, agent="claude", tier=3))
    store.finish(make_record(status=TaskStatus.PASSED, known_cost_usd=0.25, has_unknown_cost=True))
    conn = _db(tmp_path)
    assert conn.execute("SELECT cost_usd FROM attempts ORDER BY n").fetchall() == [(0.25,), (None,)]
    total, unknown, status = conn.execute(
        "SELECT total_cost_usd, cost_unknown, status FROM tasks"
    ).fetchone()
    assert (total, unknown, status) == (0.25, 1, "passed")


def test_record_attempt_is_idempotent_and_updates_evidence(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record())
    store.record_attempt(make_attempt(verify=None))
    store.record_attempt(make_attempt(verify=False, review=False))
    rows = _db(tmp_path).execute("SELECT verify_passed, review_passed FROM attempts").fetchall()
    assert rows == [(0, 0)]


def test_decision_is_recorded_once_and_sets_category(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record())
    store.record_decision(make_decision())
    store.record_decision(make_decision())
    conn = _db(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM decisions").fetchone() == (1,)
    assert conn.execute("SELECT task_type, complexity FROM tasks").fetchone() == ("bugfix", 3)


def test_unknown_task_raises_key_error(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record())
    with pytest.raises(KeyError):
        store.record_attempt(make_attempt(task_id="ghost"))
    with pytest.raises(KeyError):
        store.record_decision(make_decision(task_id="ghost"))


def test_begin_never_raises_a_persisted_cap(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.begin(make_task(), make_record(max_usd=1.0))
    store.begin(make_task(), make_record(max_usd=3.0))
    assert _db(tmp_path).execute("SELECT max_usd FROM tasks").fetchone() == (1.0,)


# -- category history ---------------------------------------------------------------------


def _finished(
    store: SqliteTelemetryStore,
    task_id: str,
    minutes: int,
    attempts: list,  # type: ignore[type-arg]
    *,
    task_type: str = "bugfix",
    status: TaskStatus = TaskStatus.PASSED,
) -> None:
    store.begin(make_task(task_id), make_record(task_id, minutes=minutes))
    store.record_decision(make_decision(task_id, task_type=task_type))
    for attempt in attempts:
        store.record_attempt(attempt)
    store.finish(make_record(task_id, minutes=minutes, status=status))


def test_history_counts_starting_tier_not_every_escalation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _finished(
        store,
        "t1",
        0,
        [
            make_attempt("t1", 1, agent="local", tier=1, verify=False),
            make_attempt("t1", 2, agent="codex", tier=2, verify=True),
        ],
    )
    samples = store.category_history("bugfix", 10)
    assert [(s.task_id, s.tier, s.passed) for s in samples] == [("t1", 1, False)]


def test_history_failed_verification_or_blocking_review_is_a_failure(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _finished(store, "ok", 0, [make_attempt("ok", 1)])
    _finished(store, "vf", 1, [make_attempt("vf", 1, verify=False)])
    _finished(
        store,
        "rv",
        2,
        [make_attempt("rv", 1), make_attempt("rv", 2, role="review", review=False, verify=None)],
    )
    _finished(store, "partial", 3, [make_attempt("partial", 1, status="partial")])
    _finished(store, "unverified", 4, [make_attempt("unverified", 1, verify=None)])
    outcome = {s.task_id: s.passed for s in store.category_history("bugfix", 10)}
    assert outcome == {
        "ok": True,
        "vf": False,
        "rv": False,
        "partial": False,
        "unverified": False,
    }


def test_history_readonly_task_without_verification_can_pass(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _finished(store, "ro", 0, [make_attempt("ro", 1, verify=None, readonly=True)])
    assert [s.passed for s in store.category_history("bugfix", 5)] == [True]


def test_history_window_is_newest_first_and_per_type_when_type_is_none(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for i in range(4):
        _finished(store, f"b{i}", i, [make_attempt(f"b{i}", 1)], task_type="bugfix")
        _finished(store, f"f{i}", i, [make_attempt(f"f{i}", 1)], task_type="feature")
    only = store.category_history("bugfix", 2)
    assert [s.task_id for s in only] == ["b3", "b2"]
    every = store.category_history(None, 2)
    assert [(s.task_type, s.task_id) for s in every] == [
        ("bugfix", "b3"),
        ("bugfix", "b2"),
        ("feature", "f3"),
        ("feature", "f2"),
    ]


def test_history_ignores_non_terminal_tasks(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _finished(store, "run", 0, [make_attempt("run", 1)], status=TaskStatus.RUNNING)
    assert store.category_history(None, 5) == []


def test_history_does_not_migrate_a_legacy_database(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.executescript(V1.read_text())
    conn.commit()
    conn.close()
    assert _store(tmp_path).category_history(None, 5) == []
    assert _db(tmp_path).execute("PRAGMA user_version").fetchone() == (1,)
