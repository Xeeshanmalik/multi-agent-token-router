"""Coordinator-owned transactional initialization and migration of telemetry databases."""

import sqlite3
from collections.abc import Iterator
from importlib.resources import files

from agentstack.contracts import TELEMETRY_SCHEMA_VERSION, telemetry_schema_sql


class MigrationError(RuntimeError):
    """A database has an unknown version or cannot be migrated without guessing."""


def _statements(script: str) -> Iterator[str]:
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if any(line.strip() and not line.lstrip().startswith("--") for line in pending.splitlines()):
        raise MigrationError("incomplete coordinator-owned SQL statement")


def migrate_telemetry(connection: sqlite3.Connection) -> None:
    """Initialize or migrate supported versions atomically, preserving all existing rows.

    Call on a connection without a caller-owned transaction. The version is checked under
    BEGIN IMMEDIATE so simultaneous openers cannot both apply the same ALTER statements.
    """
    if connection.in_transaction:
        raise MigrationError("finish the caller-owned transaction before migration")
    if connection.execute("PRAGMA user_version").fetchone()[0] > TELEMETRY_SCHEMA_VERSION:
        raise MigrationError("unsupported future telemetry schema version")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if version == 0 and not tables:
            scripts = [telemetry_schema_sql()]
        elif version in (1, 2, 3) and "tasks" in tables:
            scripts = [
                files("agentstack.telemetry").joinpath(f"migration_{n:03d}.sql").read_text()
                for n in range(version + 1, TELEMETRY_SCHEMA_VERSION + 1)
            ]
        elif version == TELEMETRY_SCHEMA_VERSION and {
            "budget_reservations",
            "context_measurements",
            "adaptive_outcomes",
            "adaptive_decisions",
            "evaluation_runs",
            "evaluation_cases",
        }.issubset(tables):
            if "evaluation_run_id" not in {
                row[1] for row in connection.execute("PRAGMA table_info(tasks)")
            }:
                raise MigrationError("inconsistent evaluation task provenance column")
            connection.commit()
            return
        else:
            raise MigrationError(f"unsupported or inconsistent telemetry schema version {version}")
        for script in scripts:
            for statement in _statements(script):
                connection.execute(statement)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
