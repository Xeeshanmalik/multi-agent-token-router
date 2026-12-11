"""Persistence: immutable revisions, idempotency, corruption, traversal and interruption."""

import hashlib
import os
from pathlib import Path

import pytest
from test_m4_brief_fakes import FakeCounter

from agentstack.context.brief_files import BriefStoreError
from agentstack.context.briefs import BriefBuilder
from agentstack.contracts import BriefDocument

BUILDER = BriefBuilder(None, FakeCounter())


def _doc(task_id: str = "t1", revision: int = 1, goal: str = "Fix it") -> BriefDocument:
    return BriefDocument(task_id=task_id, revision=revision, goal=goal)


def test_persist_writes_the_exact_bytes_at_the_revision_digest_path(tmp_path: Path) -> None:
    ref = BUILDER.persist(tmp_path, _doc(goal="héllo 日本"))
    expected = tmp_path.resolve() / ".agentstack" / "briefs" / "t1" / f"r1-{ref.content_sha256}.md"
    assert ref.path == expected
    assert hashlib.sha256(ref.path.read_bytes()).hexdigest() == ref.content_sha256
    assert ref.tokens.identity == "fake-counter-v1"


def test_identical_repeat_is_idempotent(tmp_path: Path) -> None:
    first = BUILDER.persist(tmp_path, _doc())
    before = first.path.stat().st_mtime_ns
    assert BUILDER.persist(tmp_path, _doc()) == first
    assert first.path.stat().st_mtime_ns == before
    assert [p.name for p in first.path.parent.iterdir()] == [first.path.name]


def test_same_revision_with_different_content_is_a_separate_candidate(tmp_path: Path) -> None:
    one = BUILDER.persist(tmp_path, _doc(goal="one"))
    two = BUILDER.persist(tmp_path, _doc(goal="two"))
    assert one.path != two.path
    assert "one" in one.path.read_text()
    assert "two" in two.path.read_text()


def test_corrupt_existing_revision_is_refused_and_left_alone(tmp_path: Path) -> None:
    ref = BUILDER.persist(tmp_path, _doc())
    ref.path.write_text("tampered")
    with pytest.raises(BriefStoreError, match="corrupt"):
        BUILDER.persist(tmp_path, _doc())
    assert ref.path.read_text() == "tampered"


@pytest.mark.parametrize("bad", ["../escape", "a/b", ".hidden", "x..y"])
def test_unsafe_task_ids_are_refused(tmp_path: Path, bad: str) -> None:
    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(BriefStoreError, match="invalid task id"):
        BUILDER.persist(project, _doc(task_id=bad))
    assert list(tmp_path.iterdir()) == [project]
    assert list(project.iterdir()) == []


@pytest.mark.parametrize("link_at", [".agentstack", ".agentstack/briefs", ".agentstack/briefs/t1"])
def test_symlinked_directories_cannot_redirect_writes(tmp_path: Path, link_at: str) -> None:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    link = project / link_at
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    with pytest.raises(BriefStoreError, match="real directory"):
        BUILDER.persist(project, _doc())
    assert list(outside.iterdir()) == []


def test_symlink_at_the_digest_path_is_refused(tmp_path: Path) -> None:
    ref = BUILDER.persist(tmp_path, _doc())
    target = tmp_path / "elsewhere.md"
    target.write_bytes(ref.path.read_bytes())  # even with identical contents
    ref.path.unlink()
    ref.path.symlink_to(target)
    with pytest.raises(BriefStoreError):
        BUILDER.persist(tmp_path, _doc())


def test_interrupted_publish_leaves_no_partial_or_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("interrupted")

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(OSError, match="interrupted"):
        BUILDER.persist(tmp_path, _doc())
    assert list((tmp_path / ".agentstack" / "briefs" / "t1").iterdir()) == []
    monkeypatch.undo()
    assert BUILDER.persist(tmp_path, _doc()).path.is_file()


def test_missing_project_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BriefStoreError, match="does not exist"):
        BUILDER.persist(tmp_path / "nope", _doc())
    assert not (tmp_path / "nope").exists()


def test_constructing_a_builder_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    BriefBuilder(None, FakeCounter())
    assert list(tmp_path.iterdir()) == []
