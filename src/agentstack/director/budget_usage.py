"""Read-side budget accounting: what is already spent or held, from one SQLite connection.

Window rules (see docs/m3-interfaces.md): the day USD total is the ledger plus the USD of
`reserved` and `unknown` reservations; the hour call count is the ledger plus `reserved` rows
(a started call is already in the ledger, so it is never counted twice); a task's total covers
every role and uses actual cost for settled rows, reserved USD for held rows, 0 for cancelled.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, tzinfo

from agentstack.contracts import TELEMETRY_SCHEMA_VERSION


class UnsafeStoreError(RuntimeError):
    """The database cannot be read safely for budgeting (legacy or inconsistent schema)."""


@dataclass(frozen=True)
class Usage:
    """Budget usage for one provider in the active window and one task."""

    day_usd: float
    hour_calls: int
    task_used_usd: float
    task_cap_usd: float | None  # the persisted cap, None if the task row does not exist yet
    task_overrun: bool
    legacy_unknown: bool


def check_store(conn: sqlite3.Connection) -> bool:
    """Accept known additive budget layouts, or False for an empty store with no usage.

    Raises UnsafeStoreError for a legacy (v1) or otherwise inconsistent database.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if version == 0 and not tables:
        return False
    if version not in (2, 3, TELEMETRY_SCHEMA_VERSION) or "budget_reservations" not in tables:
        raise UnsafeStoreError("telemetry database needs migration before cloud admission")
    return True


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> float:
    value = conn.execute(sql, params).fetchone()[0]
    return float(value or 0)


def _legacy_unknown(conn: sqlite3.Connection, agent: str, day: date, zone: tzinfo | None) -> bool:
    """True if a cloud attempt with NULL cost and no reservation falls on `day` (unbounded)."""
    rows = conn.execute(
        "SELECT t.created_at FROM attempts a JOIN tasks t ON t.id = a.task_id"
        " WHERE a.agent = ? AND a.cost_usd IS NULL AND NOT EXISTS ("
        " SELECT 1 FROM budget_reservations r WHERE r.task_id = a.task_id AND r.n = a.n)",
        (agent,),
    )
    for (created,) in rows:
        when = datetime.fromisoformat(created)
        if when.tzinfo is not None and zone is not None:
            when = when.astimezone(zone)
        if when.date() == day:
            return True
    return False


def read_usage(conn: sqlite3.Connection, task_id: str, agent: str, now: datetime) -> Usage:
    """Return the usage of `agent` (a cloud provider) in `now`'s day/hour and of `task_id`."""
    day, hour = now.date(), now.hour
    key = (day.isoformat(), agent)
    ledger_usd = _scalar(
        conn, "SELECT SUM(usd) FROM budget_ledger WHERE day = ? AND provider = ?", key
    )
    held_usd = _scalar(
        conn,
        "SELECT SUM(reserved_usd) FROM budget_reservations"
        " WHERE day = ? AND agent = ? AND status IN ('reserved', 'unknown')",
        key,
    )
    ledger_calls = _scalar(
        conn,
        "SELECT SUM(calls) FROM budget_ledger WHERE day = ? AND hour = ? AND provider = ?",
        (day.isoformat(), hour, agent),
    )
    held_calls = _scalar(
        conn,
        "SELECT COUNT(*) FROM budget_reservations"
        " WHERE day = ? AND hour = ? AND agent = ? AND status = 'reserved'",
        (day.isoformat(), hour, agent),
    )
    used = _scalar(
        conn,
        "SELECT SUM(CASE status WHEN 'settled' THEN COALESCE(actual_usd, 0)"
        " WHEN 'cancelled' THEN 0 ELSE reserved_usd END)"
        " FROM budget_reservations WHERE task_id = ?",
        (task_id,),
    )
    overrun = _scalar(
        conn,
        "SELECT COUNT(*) FROM budget_reservations"
        " WHERE task_id = ? AND status = 'settled' AND actual_usd > reserved_usd",
        (task_id,),
    )
    row = conn.execute("SELECT max_usd FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return Usage(
        day_usd=ledger_usd + held_usd,
        hour_calls=int(ledger_calls + held_calls),
        task_used_usd=used,
        task_cap_usd=None if row is None or row[0] is None else float(row[0]),
        task_overrun=overrun > 0,
        legacy_unknown=_legacy_unknown(conn, agent, day, now.tzinfo),
    )
