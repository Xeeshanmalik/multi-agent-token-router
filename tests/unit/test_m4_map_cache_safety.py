"""Unsafe cache entries must be rejected without blocking on repository-controlled IPC."""

import os
from pathlib import Path

import pytest

from agentstack.context import cache


def test_fifo_cache_is_opened_nonblocking_and_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / ".agentstack" / "cache"
    directory.mkdir(parents=True)
    head = "a" * 40
    target = directory / f"repomap-{head}.json"
    os.mkfifo(target)
    real_open = os.open

    def guarded_open(path: str | Path, flags: int, mode: int = 0o777) -> int:
        if Path(path) == target:
            # Fail before the syscall on a regression, rather than hanging the test suite.
            assert flags & os.O_NONBLOCK
        return real_open(path, flags, mode)

    monkeypatch.setattr(cache.os, "open", guarded_open)
    assert cache.load_cache(tmp_path, head) == (
        {},
        "repository map cache ignored: not a regular file",
    )
