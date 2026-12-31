"""Bounded metadata-only adaptive/evaluation storage using shared SQLite snapshots."""

import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from agentstack.contracts import (
    TELEMETRY_SCHEMA_VERSION,
    AdaptiveMetricsReport,
    AdaptiveObservation,
    GoldenCaseResult,
    GoldenRunRecord,
)
from agentstack.reporting.adaptive import (
    MAX_PAYLOAD_BYTES,
    MAX_ROWS,
    summarize_adaptive,
    validated,
)
from agentstack.telemetry.db_conn import Database

_T = TypeVar("_T", bound=BaseModel)
_ERROR = "Invalid adaptive metrics metadata."


def _decode[T: BaseModel](payload: object, model: type[T]) -> T:
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError(_ERROR)
    try:
        return model.model_validate_json(payload)
    except (ValueError, TypeError):
        raise ValueError(_ERROR) from None


def _rows(
    conn: sqlite3.Connection,
    columns: str,
    table: str,
    where: str = "",
    params: tuple[object, ...] = (),
) -> list[tuple[object, ...]]:
    # The table/column/where fragments are internal constants; only values are bound.
    query = (
        f"SELECT {columns}, CASE WHEN length(CAST(payload_json AS BLOB)) <= "  # noqa: S608
        f"{MAX_PAYLOAD_BYTES} THEN payload_json ELSE NULL END FROM {table} {where}"
    )
    rows = conn.execute(query, params).fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("Adaptive metrics population exceeds read limit.")
    return [tuple(row) for row in rows]


def _decisions(conn: sqlite3.Connection, task_id: str | None = None) -> list[AdaptiveObservation]:
    found = []
    for task, created, evidence, task_exists, payload in _rows(
        conn,
        "task_id,created_at,evidence,EXISTS(SELECT 1 FROM tasks WHERE id=task_id)",
        "adaptive_decisions",
        "WHERE task_id=?" if task_id is not None else "",
        (task_id,) if task_id is not None else (),
    ):
        record = _decode(payload, AdaptiveObservation)
        if task_exists != 1 or (task, created, evidence) != (
            record.task_id,
            record.created_at.astimezone(UTC).isoformat(),
            record.evidence,
        ):
            raise ValueError(_ERROR)
        found.append(record)
    return found


def _runs(conn: sqlite3.Connection, run_id: str | None = None) -> list[GoldenRunRecord]:
    found = []
    for ident, created, evidence, digest, repo, status, payload in _rows(
        conn,
        "run_id,created_at,evidence,manifest_digest,repo_hash,status",
        "evaluation_runs",
        "WHERE run_id=?" if run_id is not None else "",
        (run_id,) if run_id is not None else (),
    ):
        record = _decode(payload, GoldenRunRecord)
        if (ident, created, evidence, digest, repo, status) != (
            record.run_id,
            record.created_at.astimezone(UTC).isoformat(),
            record.evidence,
            record.manifest_digest,
            record.repo_hash,
            record.status,
        ):
            raise ValueError(_ERROR)
        found.append(record)
    return found


def _cases(
    conn: sqlite3.Connection,
    identity: tuple[str, str] | None = None,
) -> list[GoldenCaseResult]:
    found = []
    for run, case, task, task_exists, payload in _rows(
        conn,
        "run_id,case_id,task_id,"
        "CASE WHEN task_id IS NULL THEN 1 ELSE EXISTS(SELECT 1 FROM tasks WHERE id=task_id) END",
        "evaluation_cases",
        "WHERE run_id=? AND case_id=?" if identity is not None else "",
        identity if identity is not None else (),
    ):
        record = _decode(payload, GoldenCaseResult)
        if task_exists != 1 or (run, case, task) != (record.run_id, record.case_id, record.task_id):
            raise ValueError(_ERROR)
        found.append(record)
    return found


def _capacity(conn: sqlite3.Connection, table: str) -> None:
    queries = {
        "adaptive_decisions": "SELECT COUNT(*) FROM adaptive_decisions",
        "evaluation_runs": "SELECT COUNT(*) FROM evaluation_runs",
        "evaluation_cases": "SELECT COUNT(*) FROM evaluation_cases",
    }
    if conn.execute(queries[table]).fetchone()[0] >= MAX_ROWS:
        raise ValueError("Adaptive metrics population exceeds write limit.")


def _current(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] != TELEMETRY_SCHEMA_VERSION:
        raise ValueError("Unsupported telemetry schema for adaptive metrics.")


class SqliteAdaptiveMetricsStore:
    """Lazy, atomic records with noncreating/nonmigrating snapshot reads."""

    def __init__(self, path: Path, *, now: Callable[[], datetime] | None = None) -> None:
        self._db = Database(path)
        self._now = now or (lambda: datetime.now(UTC))

    def record_decision(self, observation: AdaptiveObservation) -> None:
        """Record one task's immutable decision; exact repeats are idempotent."""
        record = validated(observation, AdaptiveObservation)
        with self._db.transaction() as conn:
            _current(conn)
            previous = _decisions(conn, record.task_id)
            if previous:
                if previous[0] != record:
                    raise ValueError("Adaptive decision already recorded differently.")
                return
            if conn.execute("SELECT 1 FROM tasks WHERE id=?", (record.task_id,)).fetchone() is None:
                raise ValueError("Adaptive decision requires an existing task.")
            _capacity(conn, "adaptive_decisions")
            conn.execute(
                "INSERT INTO adaptive_decisions VALUES (?,?,?,?)",
                (
                    record.task_id,
                    record.created_at.astimezone(UTC).isoformat(),
                    record.evidence,
                    record.model_dump_json(),
                ),
            )

    def record_run(self, run: GoldenRunRecord) -> None:
        """Insert a run or advance running to one terminal status with immutable identity."""
        record = validated(run, GoldenRunRecord)
        with self._db.transaction() as conn:
            _current(conn)
            previous = _runs(conn, record.run_id)
            if previous:
                old = previous[0]
                if old == record:
                    return
                if (
                    old.status != "running"
                    or record.status == "running"
                    or old.model_dump(exclude={"status"}) != record.model_dump(exclude={"status"})
                ):
                    raise ValueError("Golden run already recorded differently.")
                conn.execute(
                    "UPDATE evaluation_runs SET status=?, payload_json=? WHERE run_id=?",
                    (record.status, record.model_dump_json(), record.run_id),
                )
                return
            _capacity(conn, "evaluation_runs")
            conn.execute(
                "INSERT INTO evaluation_runs VALUES (?,?,?,?,?,?,?)",
                (
                    record.run_id,
                    record.created_at.astimezone(UTC).isoformat(),
                    record.evidence,
                    record.manifest_digest,
                    record.repo_hash,
                    record.status,
                    record.model_dump_json(),
                ),
            )

    def record_case(self, case: GoldenCaseResult) -> None:
        """Record an immutable receipt under its existing run; never create task rows."""
        record = validated(case, GoldenCaseResult)
        with self._db.transaction() as conn:
            _current(conn)
            parents = _runs(conn, record.run_id)
            if not parents or parents[0].evidence != record.evidence:
                raise ValueError("Golden case requires a matching existing run.")
            previous = _cases(conn, (record.run_id, record.case_id))
            if previous:
                if previous[0] != record:
                    raise ValueError("Golden case already recorded differently.")
                return
            if (
                record.task_id is not None
                and conn.execute(
                    "SELECT 1 FROM tasks WHERE id=?",
                    (record.task_id,),
                ).fetchone()
                is None
            ):
                raise ValueError("Golden case requires an existing referenced task.")
            count = conn.execute(
                "SELECT COUNT(*) FROM evaluation_cases WHERE run_id=?",
                (record.run_id,),
            ).fetchone()[0]
            if count >= parents[0].total_cases:
                raise ValueError("Golden case population exceeds run size.")
            _capacity(conn, "evaluation_cases")
            conn.execute(
                "INSERT INTO evaluation_cases VALUES (?,?,?,?)",
                (record.run_id, record.case_id, record.task_id, record.model_dump_json()),
            )

    def snapshot(self, since: str = "7d") -> AdaptiveMetricsReport:
        """Read one bounded snapshot; old schemas expose no M6 data, future schemas fail."""
        match = re.fullmatch(r"([1-9][0-9]{0,4})([hd])", since)
        if match is None:
            raise ValueError("window must be positive hours or days, e.g. 24h or 7d")
        count = int(match[1])
        span = timedelta(hours=count) if match[2] == "h" else timedelta(days=count)
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("adaptive metrics clock must be timezone-aware")
        cutoff = now - span
        try:
            with self._db.read() as conn:
                decisions: list[AdaptiveObservation] = []
                runs: list[GoldenRunRecord] = []
                cases: list[GoldenCaseResult] = []
                if conn is not None:
                    version = conn.execute("PRAGMA user_version").fetchone()[0]
                    if version > TELEMETRY_SCHEMA_VERSION or version < 0:
                        raise ValueError("Unsupported telemetry schema for adaptive metrics.")
                    if version == TELEMETRY_SCHEMA_VERSION:
                        all_decisions, all_runs, all_cases = (
                            _decisions(conn),
                            _runs(conn),
                            _cases(conn),
                        )
                        # Validate all rows before selection: corrupt older metadata must not hide.
                        summarize_adaptive(all_decisions, all_runs, all_cases)
                        decisions = [row for row in all_decisions if row.created_at >= cutoff]
                        runs = [row for row in all_runs if row.created_at >= cutoff]
                        wanted = {row.run_id for row in runs}
                        cases = [row for row in all_cases if row.run_id in wanted]
                return summarize_adaptive(decisions, runs, cases).model_copy(
                    update={"since": since}
                )
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            raise ValueError("Adaptive metrics metadata is invalid or unavailable.") from None
