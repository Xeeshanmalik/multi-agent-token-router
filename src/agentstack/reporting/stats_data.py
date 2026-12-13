"""Read and validate bounded metadata without querying task text or mutable stores."""

import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import ValidationError

from agentstack.contracts import AGENT_NAMES, AgentName, ContextMeasurement, TaskStatus

_MAX_ROWS = 100_000


class StatsDataError(ValueError):
    """Stats metadata is invalid; the message deliberately contains no raw database input."""


@dataclass(frozen=True)
class TaskData:
    """Only scalar counters and status from one task."""

    task_id: str
    solved: bool
    known_cost: float
    unknown_cost: bool
    escalations: int
    terminal: bool


@dataclass(frozen=True)
class AttemptData:
    """Only metadata needed for truthful attempt aggregates."""

    task_id: str
    n: int
    agent: AgentName
    tokens_in: int | None
    tokens_out: int | None
    cost: float | None


@dataclass(frozen=True)
class SettledCost:
    """A known admission charge not already supplied by its logged attempt cost."""

    task_id: str
    agent: AgentName
    amount: float


@dataclass(frozen=True)
class Admissions:
    """Missing-attempt provenance and additional, deduplicated settled charges."""

    tokens_incomplete: bool
    cost_unknown: bool
    supplemental_costs: list[SettledCost]


def rows(conn: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    """Refuse excessive metadata rather than silently truncate a statistical population."""
    found = conn.execute(sql).fetchmany(_MAX_ROWS + 1)
    if len(found) > _MAX_ROWS:
        raise StatsDataError("Telemetry exceeds the bounded stats read limit.")
    return [tuple(row) for row in found]


def stamp(value: object) -> datetime:
    """Parse a recorded aware instant; malformed input never enters a rendered error."""
    if not isinstance(value, str):
        raise StatsDataError("Invalid telemetry metadata.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise StatsDataError("Invalid telemetry metadata.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise StatsDataError("Invalid telemetry metadata.")
    return parsed


def integer(value: object) -> int:
    """Validate a nonnegative SQLite counter."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise StatsDataError("Invalid telemetry metadata.")
    return value


def amount(value: object) -> float:
    """Validate finite nonnegative USD, preserving missing separately."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StatsDataError("Invalid telemetry metadata.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise StatsDataError("Invalid telemetry metadata.") from exc
    if not math.isfinite(number) or number < 0:
        raise StatsDataError("Invalid telemetry metadata.")
    return number


def optional_count(value: object) -> int | None:
    """Missing tokens remain unknown; zero is accepted only when actually recorded."""
    return None if value is None else integer(value)


def tasks(conn: sqlite3.Connection, cutoff: datetime, version: int) -> list[TaskData]:
    """Select tasks by aware creation time, without reading task_text."""
    query = (
        "SELECT id,status,created_at,total_cost_usd,escalations,cost_unknown FROM tasks"
        if version >= 2
        else "SELECT id,status,created_at,total_cost_usd,escalations,NULL FROM tasks"
    )
    selected = []
    for ident, status, created, cost, escalations, flag in rows(conn, query):
        created_at = stamp(created)
        if not isinstance(ident, str) or not ident or not isinstance(status, str):
            raise StatsDataError("Invalid telemetry metadata.")
        try:
            state = TaskStatus(status)
        except ValueError as exc:
            raise StatsDataError("Invalid telemetry metadata.") from exc
        if flag is not None and (type(flag) is not int or flag not in (0, 1)):
            raise StatsDataError("Invalid telemetry metadata.")
        known, count = amount(cost), integer(escalations)
        if created_at >= cutoff:
            selected.append(
                TaskData(
                    ident,
                    state in (TaskStatus.PASSED, TaskStatus.MERGED),
                    known,
                    bool(flag),
                    count,
                    state
                    in (
                        TaskStatus.PASSED,
                        TaskStatus.FAILED,
                        TaskStatus.MERGED,
                        TaskStatus.DISCARDED,
                    ),
                )
            )
    return selected


def attempts(conn: sqlite3.Connection, wanted: set[str]) -> list[AttemptData]:
    """Read every attempt associated with selected tasks; no transcript/session data exists here."""
    found = []
    for ident, n, agent, tin, tout, cost in rows(
        conn, "SELECT task_id,n,agent,tokens_in,tokens_out,cost_usd FROM attempts"
    ):
        if not isinstance(ident, str) or not isinstance(agent, str) or agent not in AGENT_NAMES:
            raise StatsDataError("Invalid telemetry metadata.")
        number, inputs, outputs = integer(n), optional_count(tin), optional_count(tout)
        if number < 1:
            raise StatsDataError("Invalid telemetry metadata.")
        price = None if cost is None else amount(cost)
        if ident in wanted:
            found.append(AttemptData(ident, number, agent, inputs, outputs, price))
    return found


def outstanding(
    conn: sqlite3.Connection,
    wanted: set[str],
    logged: Mapping[tuple[str, int], AttemptData],
    version: int,
) -> Admissions:
    """Retain known settled fees without counting the same call's logged fee twice."""
    if version < 2:
        return Admissions(False, False, [])
    incomplete = unknown_cost = False
    supplemental: list[SettledCost] = []
    for ident, n, status, agent, actual in rows(
        conn, "SELECT task_id,n,status,agent,actual_usd FROM budget_reservations"
    ):
        if not isinstance(ident, str) or status not in (
            "reserved",
            "settled",
            "unknown",
            "cancelled",
        ):
            raise StatsDataError("Invalid telemetry metadata.")
        if not isinstance(agent, str) or agent not in AGENT_NAMES:
            raise StatsDataError("Invalid telemetry metadata.")
        key = (ident, integer(n))
        settled = amount(actual) if status == "settled" else None
        if ident not in wanted:
            continue
        attempt = logged.get(key)
        if attempt is not None and attempt.agent != agent:
            raise StatsDataError("Invalid telemetry metadata.")
        if settled is not None:
            if attempt is None or attempt.cost is None:
                supplemental.append(SettledCost(ident, agent, settled))
            elif not math.isclose(attempt.cost, settled, rel_tol=1e-12, abs_tol=1e-12):
                raise StatsDataError("Invalid telemetry cost metadata.")
        if attempt is None and status != "cancelled":
            incomplete = True
            unknown_cost |= agent != "local" and status in ("reserved", "unknown")
    return Admissions(incomplete, unknown_cost, supplemental)


def measurements(
    conn: sqlite3.Connection, cutoff: datetime, version: int
) -> list[ContextMeasurement]:
    """Validate existing M4 metadata using the same SQLite snapshot as the aggregates."""
    if version < 3:
        return []
    found = []
    for ident, experiment, sample, mode, evidence, created, payload in rows(
        conn,
        "SELECT task_id,experiment_id,sample_id,mode,evidence,created_at,payload_json "
        "FROM context_measurements ORDER BY created_at,task_id",
    ):
        if not isinstance(payload, (str, bytes)):
            raise StatsDataError("Invalid context measurement metadata.")
        try:
            record = ContextMeasurement.model_validate_json(payload)
        except ValidationError as exc:
            raise StatsDataError("Invalid context measurement metadata.") from exc
        if (ident, experiment, sample, mode, evidence, created) != (
            record.task_id,
            record.experiment_id,
            record.sample_id,
            record.mode,
            record.evidence,
            record.created_at.astimezone(UTC).isoformat(),
        ):
            raise StatsDataError("Invalid context measurement metadata.")
        if record.created_at >= cutoff:
            found.append(record)
    return found
