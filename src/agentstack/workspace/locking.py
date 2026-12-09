"""A bounded-wait interprocess file lock (POSIX `flock`)."""

import fcntl
import os
import time
from pathlib import Path
from types import TracebackType

from agentstack.workspace.errors import StateError


class FileLock:
    """Exclusive lock on `path`; waits at most `timeout_s`, then raises StateError.

    The lock file is never removed, so independent processes always contend on one inode.
    """

    def __init__(self, path: Path, timeout_s: float = 10.0) -> None:
        self._path = path
        self._timeout_s = timeout_s
        self._fd: int | None = None

    def __enter__(self) -> "FileLock":
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(self._path, flags, 0o600)
        deadline = time.monotonic() + self._timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise StateError(f"timed out waiting for lock {self._path.name}") from None
                time.sleep(0.02)
        self._fd = fd
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None
