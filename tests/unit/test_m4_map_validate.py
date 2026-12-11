"""RepositoryMapBuilder.validate: recheck real contents/inventory without model calls."""

import os
import time
from pathlib import Path

import pytest
from test_m4_map_support import (
    FakeLocal,
    builder,
    isolated_git_config,  # noqa: F401 - autouse fixture
    later,
    make_repo,
    run_git,
    snapshot_tree,
    write,
)

from agentstack.contracts import RepositoryMap


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo", {"a.py": "def alpha():\n    pass\n", "b.md": "# b\n"})


@pytest.fixture
def snapshot(repo: Path) -> RepositoryMap:
    return builder(FakeLocal()).build(repo, deadline=later(), persist=False)


def _valid(snapshot: RepositoryMap, local: FakeLocal | None = None) -> bool:
    return builder(local or FakeLocal()).validate(snapshot, deadline=later())


def test_fresh_snapshot_is_valid(snapshot: RepositoryMap) -> None:
    assert _valid(snapshot)


def test_validate_makes_no_model_calls(snapshot: RepositoryMap) -> None:
    local = FakeLocal()
    _valid(snapshot, local)
    assert local.calls == []


def test_validate_writes_nothing(repo: Path, snapshot: RepositoryMap) -> None:
    before = snapshot_tree(repo)
    _valid(snapshot)
    assert snapshot_tree(repo) == before


def test_content_edit_invalidates(repo: Path, snapshot: RepositoryMap) -> None:
    write(repo, {"a.py": "def other():\n    pass\n"})
    assert not _valid(snapshot)


def test_equal_size_edit_with_restored_mtime_invalidates(
    repo: Path, snapshot: RepositoryMap
) -> None:
    path = repo / "a.py"
    before = path.stat()
    path.write_text("def alphb():\n    pass\n")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not _valid(snapshot)


def test_new_untracked_file_invalidates(repo: Path, snapshot: RepositoryMap) -> None:
    write(repo, {"c.py": "x = 1\n"})
    assert not _valid(snapshot)


def test_deletion_invalidates(repo: Path, snapshot: RepositoryMap) -> None:
    (repo / "b.md").unlink()
    assert not _valid(snapshot)


def test_new_commit_invalidates(repo: Path, snapshot: RepositoryMap) -> None:
    run_git(repo, "commit", "-q", "--allow-empty", "-m", "next")
    assert not _valid(snapshot)


def test_tampered_snapshot_invalidates(snapshot: RepositoryMap) -> None:
    edited = snapshot.model_copy(update={"summarizer_identity": "other"})
    assert not _valid(edited)


def test_moved_root_invalidates(snapshot: RepositoryMap, tmp_path: Path) -> None:
    edited = snapshot.model_copy(update={"repo_root": tmp_path / "missing"})
    assert not _valid(edited)


def test_expired_deadline_invalidates(snapshot: RepositoryMap) -> None:
    assert not builder(FakeLocal()).validate(snapshot, deadline=time.monotonic())
