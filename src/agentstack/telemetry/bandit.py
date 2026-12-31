"""Provenance-aware cells derived from unique, validated learning observations."""

import math
import sqlite3
from collections.abc import Sequence
from datetime import UTC
from pathlib import Path

from agentstack.contracts import (
    TELEMETRY_SCHEMA_VERSION,
    AgentName,
    BanditCell,
    EvidenceKind,
    LearningOutcome,
)
from agentstack.telemetry.db_conn import Database

_MAX_OUTCOMES = 100_000
_COLUMNS = "task_id,created_at,evidence,task_type,complexity,agent,success,cost_usd,payload_json"


def _values(outcome: LearningOutcome) -> tuple[object, ...]:
    return (
        outcome.task_id,
        outcome.created_at.astimezone(UTC).isoformat(),
        outcome.evidence,
        outcome.task_type,
        outcome.complexity,
        outcome.agent,
        None if outcome.success is None else int(outcome.success),
        outcome.cost_usd,
    )


def _outcome(row: tuple[object, ...]) -> LearningOutcome:
    payload = row[-1]
    if not isinstance(payload, str) or len(payload) > 8192:
        raise ValueError("invalid adaptive outcome payload")
    outcome = LearningOutcome.model_validate_json(payload)
    if row[:-1] != _values(outcome):
        raise ValueError("adaptive outcome columns disagree with validated payload")
    return outcome


def _version(conn: sqlite3.Connection) -> int:
    version: int = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > TELEMETRY_SCHEMA_VERSION:
        raise ValueError("unsupported future telemetry schema")
    return version


class SqliteBanditStore:
    """Lazy outcome writes and nonwriting cell reads, defaulting to live evidence."""

    def __init__(self, path: Path) -> None:
        self._db = Database(path)

    def record(self, outcome: LearningOutcome) -> None:
        """Insert once; equal repeats succeed and conflicting repeats fail atomically."""
        outcome = LearningOutcome.model_validate_json(outcome.model_dump_json())
        with self._db.transaction() as conn:
            if _version(conn) != TELEMETRY_SCHEMA_VERSION:
                raise ValueError("adaptive writes require current telemetry schema")
            previous = conn.execute(
                f"SELECT {_COLUMNS} FROM adaptive_outcomes WHERE task_id = ?",  # noqa: S608
                (outcome.task_id,),
            ).fetchone()
            if previous is not None:
                if _outcome(previous) != outcome:
                    raise ValueError("adaptive outcome already recorded differently")
                return
            if (
                conn.execute("SELECT COUNT(*) FROM adaptive_outcomes").fetchone()[0]
                >= _MAX_OUTCOMES
            ):
                raise ValueError("adaptive outcome population exceeds limit")
            conn.execute(
                f"INSERT INTO adaptive_outcomes ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)",  # noqa: S608
                (*_values(outcome), outcome.model_dump_json()),
            )

    def cells(
        self, task_type: str, complexity: int, *, evidence: EvidenceKind = "live"
    ) -> Sequence[BanditCell]:
        """Derive bounded cells for exactly one category and evidence partition."""
        # Reuse the shared record's domain checks, including strict complexity validation.
        BanditCell(task_type=task_type, complexity=complexity, agent="local", evidence=evidence)
        with self._db.read() as conn:
            if conn is None or _version(conn) < TELEMETRY_SCHEMA_VERSION:
                return []
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM adaptive_outcomes"  # noqa: S608
                " WHERE task_type = ? AND complexity = ? AND evidence = ?"
                " ORDER BY task_id LIMIT ?",
                (task_type, complexity, evidence, _MAX_OUTCOMES + 1),
            ).fetchall()
        if len(rows) > _MAX_OUTCOMES:
            raise ValueError("adaptive outcome read exceeds limit")
        grouped: dict[AgentName, list[LearningOutcome]] = {}
        for row in rows:
            outcome = _outcome(row)
            if outcome.success is None:
                continue
            grouped.setdefault(outcome.agent, []).append(outcome)
        cells: list[BanditCell] = []
        for agent in sorted(grouped):
            observations = grouped[agent]
            costs = [item.cost_usd for item in observations if item.cost_usd is not None]
            cells.append(
                BanditCell(
                    task_type=task_type,
                    complexity=complexity,
                    agent=agent,
                    evidence=evidence,
                    successes=sum(item.success is True for item in observations),
                    failures=sum(item.success is False for item in observations),
                    known_cost_samples=len(costs),
                    unknown_cost_samples=len(observations) - len(costs),
                    known_cost_total_usd=math.fsum(costs),
                )
            )
        return cells
