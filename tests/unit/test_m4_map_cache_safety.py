"""Unsafe cache entries must be rejected without blocking on repository-controlled IPC."""

import os
from pathlib import Path

import pytest

from agentstack.context import cache
from agentstack.context.map_inventory import read_file


def test_fifo_cache_is_opened_nonblocking_and_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / ".agentstack" / "cache"
    directory.mkdir(parents=True)
    head = "a" * 40
    target = directory / f"repomap-{head}.json"
    os.mkfifo(target)
    real_open = os.open

    def guarded_open(
        path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if Path(path).name == target.name:
            # Fail before the syscall on a regression, rather than hanging the test suite.
            assert flags & os.O_NONBLOCK
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache.os, "open", guarded_open)
    assert cache.load_cache(tmp_path, head) == (
        {},
        "repository map cache ignored: not a regular file",
    )


def test_cache_directory_swap_cannot_redirect_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / ".agentstack/cache"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    real_open = os.open
    swapped = False

    def race(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if str(path).startswith(".repomap-") and not swapped:
            swapped = True
            directory.rename(directory.with_name("old-cache"))
            directory.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache.os, "open", race)
    assert cache.write_cache(tmp_path, "a" * 40, []) is not None
    assert list(outside.iterdir()) == []


def test_inventory_directory_swap_never_reads_outside_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_bytes(b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.py").write_bytes(b"PRIVATE_OUTSIDE_BODY")
    real_open = os.open
    swapped = False

    def race(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if str(path) == "a.py" and not swapped:
            swapped = True
            source.rename(source.with_name("old-src"))
            source.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", race)
    result = read_file(tmp_path, "src/a.py", 1024)
    assert result is not None
    assert result.data == b"inside"
