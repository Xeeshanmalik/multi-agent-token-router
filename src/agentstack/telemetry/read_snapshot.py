"""Nonwriting SQLite reads, including committed WAL frames, from a private transient copy."""

import os
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_MAX_BYTES = 256 << 20


def _bytes(path: Path, *, optional: bool) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        raise
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise sqlite3.DatabaseError("telemetry snapshot is not a bounded regular file")
        data = handle.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise sqlite3.DatabaseError("telemetry snapshot exceeds read budget")
    return data


def _capture(path: Path) -> tuple[bytes | None, bytes | None]:
    return _bytes(path, optional=False), _bytes(Path(str(path) + "-wal"), optional=True)


@contextmanager
def readonly_snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    """Read stable DB+WAL bytes without opening SQLite on, or creating sidecars beside, source.

    SQLite mode=ro alone may create WAL sidecars; immutable mode alone loses pending committed
    WAL frames. A private 0700 transient copy preserves those frames. Double capture detects
    checkpoint/writer races; unstable input fails closed rather than reporting stale savings.
    Only the temporary copy may gain SQLite sidecars, and it is removed on every exit.
    """
    for _ in range(3):
        first = _capture(path)
        if first == _capture(path):
            break
    else:
        raise sqlite3.OperationalError("telemetry changed during read; retry the command")
    base, wal = first
    if base is None:
        raise sqlite3.DatabaseError("telemetry snapshot is absent")
    with tempfile.TemporaryDirectory(prefix="agentstack-stats-") as directory:
        snapshot = Path(directory) / "db"
        snapshot.write_bytes(base)
        if wal:
            Path(str(snapshot) + "-wal").write_bytes(wal)
        connection = sqlite3.connect(f"{snapshot.as_uri()}?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA query_only=ON")
            yield connection
        finally:
            connection.close()
