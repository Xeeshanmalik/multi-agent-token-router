"""`category_history`: terminal starting-tier outcomes per task category (read-only)."""

import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from typing import NamedTuple

from agentstack.contracts import TELEMETRY_SCHEMA_VERSION, CategorySample

_TERMINAL = ("passed", "failed", "merged")
_CHUNK = 400
_STARTING_ROLES = ("worker", "tier0")


class _Attempt(NamedTuple):
    n: int
    role: str
    tier: int
    readonly: int
    ok: int
    verify_passed: int | None
    review_passed: int | None
    worker_status: str | None


def _parse_time(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _starting_outcome(attempts: list[_Attempt]) -> tuple[int, bool] | None:
    """Return (tier, passed) for a task's first worker/tier-0 attempt, or None without one.

    The starting attempt fails if the agent failed, a worker did not report `done`, a write
    attempt lacks a passing verification, or it or the review that followed it was blocking.
    """
    start = next((a for a in attempts if a.role in _STARTING_ROLES), None)
    if start is None:
        return None
    passed = bool(start.ok)
    if start.role == "worker":
        passed = passed and start.worker_status == "done"
        passed = passed and (
            start.verify_passed == 1 if not start.readonly else start.verify_passed != 0
        )
    passed = passed and start.review_passed != 0
    later_workers = [a.n for a in attempts if a.role in _STARTING_ROLES and a.n > start.n]
    cutoff = min(later_workers, default=None)
    for review in attempts:
        in_span = review.n > start.n and (cutoff is None or review.n < cutoff)
        if review.role == "review" and in_span and review.review_passed == 0:
            passed = False
    return start.tier, passed


def category_history(
    conn: sqlite3.Connection | None, task_type: str | None, window: int
) -> list[CategorySample]:
    """Return up to `window` newest terminal tasks per type (one type if `task_type` is given).

    Missing/unsupported databases have no history; additive v2/v3 layouts remain readable.
    """
    if conn is None or window <= 0:
        return []
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version not in (2, 3, TELEMETRY_SCHEMA_VERSION):
        return []
    marks = ",".join("?" for _ in _TERMINAL)
    sql = (
        "SELECT id, task_type, created_at FROM ("  # noqa: S608 - only `?` is interpolated
        " SELECT id, task_type, created_at, ROW_NUMBER() OVER ("
        "  PARTITION BY task_type ORDER BY created_at DESC, id DESC) AS rn"
        f" FROM tasks WHERE task_type IS NOT NULL AND status IN ({marks})"
        " AND EXISTS (SELECT 1 FROM attempts a WHERE a.task_id = tasks.id"
        "  AND a.role IN ('worker', 'tier0'))"
    )
    params: list[object] = [*_TERMINAL]
    if version >= 4:
        sql += " AND evaluation_run_id IS NULL"
    if task_type is not None:
        sql += " AND task_type = ?"
        params.append(task_type)
    sql += ") WHERE rn <= ? ORDER BY task_type, created_at DESC, id DESC"
    params.append(window)
    tasks = conn.execute(sql, params).fetchall()
    by_task: dict[str, list[_Attempt]] = defaultdict(list)
    ids = [row[0] for row in tasks]
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i : i + _CHUNK]
        rows = conn.execute(
            "SELECT task_id, n, role, tier, readonly, ok, verify_passed, review_passed,"  # noqa: S608
            " worker_status FROM attempts WHERE task_id IN ("
            + ",".join("?" for _ in chunk)
            + ") ORDER BY task_id, n",
            chunk,
        )
        for row in rows:
            by_task[row[0]].append(_Attempt(*row[1:]))
    samples: list[CategorySample] = []
    for task_id, kind, created in tasks:
        outcome = _starting_outcome(by_task[task_id])
        if outcome is not None:
            samples.append(
                CategorySample(
                    task_id=task_id,
                    task_type=kind,
                    tier=outcome[0],
                    passed=outcome[1],
                    created_at=_parse_time(created),
                )
            )
    return samples
