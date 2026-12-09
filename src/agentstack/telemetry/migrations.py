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
    """Initialize v2 or migrate v1 atomically, preserving rows and rejecting future versions.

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
            script = telemetry_schema_sql()
        elif version == 1:
            script = files("agentstack.telemetry").joinpath("migration_002.sql").read_text()
        elif version == TELEMETRY_SCHEMA_VERSION and "budget_reservations" in tables:
            connection.commit()
            return
        else:
            raise MigrationError(f"unsupported or inconsistent telemetry schema version {version}")
        for statement in _statements(script):
            connection.execute(statement)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
