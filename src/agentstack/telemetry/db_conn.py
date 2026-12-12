"""Lazy SQLite access shared by telemetry and budgets.

Nothing touches the filesystem until first use. Reads use a private transient DB/WAL snapshot
and never create durable files or migrate the source; writes apply `migrate_telemetry`. Each
operation uses its own short-lived connection, so independent clients (threads or processes)
coordinate only through SQLite locks.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from agentstack.telemetry.migrations import migrate_telemetry
from agentstack.telemetry.read_snapshot import readonly_snapshot

BUSY_TIMEOUT_S = 15.0


class Database:
    """A telemetry database path with lazy, migrating writes and non-creating reads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._ready = False

    def _connect(self, uri: str, *, uri_mode: bool) -> sqlite3.Connection:
        conn = sqlite3.connect(uri, uri=uri_mode, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection | None]:
        """Yield a nonwriting source snapshot, or None if the database file does not exist."""
        if not self.path.is_file():
            yield None
            return
        with readonly_snapshot(self.path) as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside BEGIN IMMEDIATE; commit on success, roll back on error."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect(str(self.path), uri_mode=False)
        try:
            if not self._ready:
                migrate_telemetry(conn)
                self._ready = True
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()
