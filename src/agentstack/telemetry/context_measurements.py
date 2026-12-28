"""Metadata-only comparison observations with lazy writes and strictly read-only stats."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from agentstack.contracts import TELEMETRY_SCHEMA_VERSION, ContextConflictError, ContextMeasurement
from agentstack.telemetry.db_conn import Database


class SqliteContextMeasurementStore:
    """Store validated observations by task; constructing or listing creates nothing."""

    def __init__(self, db_path: Path) -> None:
        self._db = Database(db_path)

    def put(self, record: ContextMeasurement) -> None:
        """Insert once, accepting identical repeats and rejecting conflicting replacements."""
        record = ContextMeasurement.model_validate_json(record.model_dump_json())
        with self._db.transaction() as conn:
            previous = conn.execute(
                "SELECT payload_json FROM context_measurements WHERE task_id = ?",
                (record.task_id,),
            ).fetchone()
            if previous is not None:
                if ContextMeasurement.model_validate_json(previous[0]) != record:
                    raise ContextConflictError("measurement already recorded differently")
                return
            conn.execute(
                "INSERT INTO context_measurements VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.task_id,
                    record.experiment_id,
                    record.sample_id,
                    record.mode,
                    record.evidence,
                    record.created_at.astimezone(UTC).isoformat(),
                    record.model_dump_json(),
                ),
            )

    def list(self, *, since: datetime) -> Sequence[ContextMeasurement]:
        """Read existing observations; malformed records raise rather than disappear."""
        if since.tzinfo is None or since.utcoffset() is None:
            raise ValueError("since must be timezone-aware")
        with self._db.read() as conn:
            if conn is None:
                return []
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > TELEMETRY_SCHEMA_VERSION:
                raise ValueError("unsupported future telemetry schema")
            if version < 3:
                return []
            rows = conn.execute(
                "SELECT task_id, experiment_id, sample_id, mode, evidence, created_at,"
                " payload_json FROM context_measurements ORDER BY created_at, task_id"
            ).fetchall()
            records: list[ContextMeasurement] = []
            for task, experiment, sample, mode, evidence, created, payload in rows:
                try:
                    record = ContextMeasurement.model_validate_json(payload)
                except ValidationError as exc:
                    raise ValueError("invalid context measurement record") from exc
                if (task, experiment, sample, mode, evidence, created) != (
                    record.task_id,
                    record.experiment_id,
                    record.sample_id,
                    record.mode,
                    record.evidence,
                    record.created_at.astimezone(UTC).isoformat(),
                ):
                    raise ValueError("measurement columns disagree with validated payload")
                if record.created_at >= since:
                    records.append(record)
            return records
