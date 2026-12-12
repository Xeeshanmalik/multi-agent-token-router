"""Stale snapshots, deadlines, symlinks, traversal and managed artifacts."""

import os
import time
from pathlib import Path

import pytest
from test_m4_select_support import FakeMapper, make_snapshot, paths, select

from agentstack.contracts import MapFile, RepositoryMap, StaleContextError


def one_file(tmp_path: Path) -> RepositoryMap:
    return make_snapshot(tmp_path / "r", {"a.py": "needle\nsecond\n"})


def test_the_snapshot_is_validated_before_and_after_ranking(tmp_path: Path) -> None:
    mapper = FakeMapper()
    select(one_file(tmp_path), "needle", mapper=mapper)
    assert mapper.validations == 2


@pytest.mark.parametrize("answers", [[False], [True, False]])
def test_a_snapshot_that_is_or_becomes_stale_is_refused(
    tmp_path: Path, answers: list[bool | Exception]
) -> None:
    mapper = FakeMapper()
    mapper.answers = answers
    with pytest.raises(StaleContextError):
        select(one_file(tmp_path), "needle", mapper=mapper)


@pytest.mark.parametrize("error", [OSError("gone"), RuntimeError("boom"), ValueError("bad")])
def test_an_unverifiable_snapshot_is_refused(tmp_path: Path, error: Exception) -> None:
    mapper = FakeMapper()
    mapper.answers = [error]
    with pytest.raises(StaleContextError, match="cannot be verified"):
        select(one_file(tmp_path), "needle", mapper=mapper)


def test_a_same_size_edit_with_restored_mtime_is_caught_by_digest(tmp_path: Path) -> None:
    snapshot = one_file(tmp_path)
    target = snapshot.repo_root / "a.py"
    before = target.stat()
    target.write_text("needle\nSECOND\n", encoding="utf-8")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    mapper = FakeMapper()
    mapper.answers = [True, True]  # even a mapper that misses it cannot make us trust it
    with pytest.raises(StaleContextError, match="changed since"):
        select(snapshot, "needle", mapper=mapper)


def test_a_changed_inventory_is_refused(tmp_path: Path) -> None:
    snapshot = one_file(tmp_path)
    (snapshot.repo_root / "new.py").write_text("x\n", encoding="utf-8")
    with pytest.raises(StaleContextError):
        select(snapshot, "needle")


def test_a_deleted_selected_file_is_refused(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"needle.py": "x\n"})
    (snapshot.repo_root / "needle.py").unlink()
    mapper = FakeMapper()
    mapper.answers = [True, True]
    with pytest.raises(StaleContextError, match="cannot be read"):
        select(snapshot, "needle", mapper=mapper)


def test_a_missing_repository_is_refused(tmp_path: Path) -> None:
    snapshot = one_file(tmp_path).model_copy(update={"repo_root": tmp_path / "nowhere"})
    with pytest.raises(StaleContextError):
        select(snapshot, "needle")


def test_an_expired_deadline_returns_nothing(tmp_path: Path) -> None:
    mapper = FakeMapper()
    with pytest.raises(StaleContextError, match="deadline"):
        select(one_file(tmp_path), "needle", mapper=mapper, deadline=time.monotonic() - 1)
    assert mapper.validations == 0


def test_a_deadline_passing_during_validation_returns_nothing(tmp_path: Path) -> None:
    class Slow(FakeMapper):
        def validate(self, snapshot: RepositoryMap, *, deadline: float | None) -> bool:
            time.sleep(0.05)
            return True

    with pytest.raises(StaleContextError, match="deadline"):
        select(one_file(tmp_path), "needle", mapper=Slow(), deadline=time.monotonic() + 0.01)


def trusting() -> FakeMapper:
    mapper = FakeMapper()
    mapper.answers = [True, True]
    return mapper


def test_a_symlink_to_outside_the_repository_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text("needle OUTSIDE\n", encoding="utf-8")
    snapshot = make_snapshot(tmp_path / "r", {"needle.py": "needle\n", "a.py": "x\n"})
    (snapshot.repo_root / "needle.py").unlink()
    (snapshot.repo_root / "needle.py").symlink_to(outside)
    pack = select(snapshot, "needle", mapper=trusting())
    assert pack.references == []
    assert any("symlinked" in w for w in pack.warnings)


def test_a_symlinked_directory_is_never_followed(tmp_path: Path) -> None:
    snapshot = make_snapshot(tmp_path / "r", {"pkg/needle.py": "needle\n"})
    real = tmp_path / "elsewhere"
    (snapshot.repo_root / "pkg").rename(real)
    (snapshot.repo_root / "pkg").symlink_to(real, target_is_directory=True)
    assert select(snapshot, "needle", mapper=trusting()).references == []


def test_managed_artifacts_are_never_selected(tmp_path: Path) -> None:
    snapshot = make_snapshot(
        tmp_path / "r",
        {".agentstack/briefs/needle.md": "needle\n", "a.py": "needle\n"},
    )
    assert paths(select(snapshot, "needle")) == ["a.py"]


@pytest.mark.parametrize("path", ["../outside.py", "/etc/passwd", "a/../../b.py"])
def test_traversal_paths_cannot_enter_a_snapshot(path: str) -> None:
    with pytest.raises(ValueError, match="repository-relative"):
        MapFile(path=path, language="x", parser="uninspected", skipped_reason="x")
