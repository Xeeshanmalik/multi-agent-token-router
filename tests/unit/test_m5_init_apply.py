"""Guarded initialization apply: preconditions, idempotency, bounds and isolated file failures."""

import os
import stat
from pathlib import Path

import pytest

from agentstack.contracts import InitChange
from agentstack.onboarding import init_io
from agentstack.onboarding.init import ProjectInitializer
from agentstack.onboarding.init_io import InitError


def test_first_apply_and_repeat_are_idempotent(tmp_path: Path) -> None:
    init = ProjectInitializer()
    first = init.apply(init.plan(tmp_path, verify="pytest -q"))
    assert len(first.written) == 6
    assert (tmp_path / "CLAUDE.md").readlink() == Path("AGENTS.md")
    assert (tmp_path / "GEMINI.md").readlink() == Path("AGENTS.md")
    before = {p.name: p.lstat().st_mtime_ns for p in tmp_path.iterdir()}
    second = init.apply(init.plan(tmp_path))
    assert second.written == []
    assert {p.name: p.lstat().st_mtime_ns for p in tmp_path.iterdir()} == before


def test_all_conflicts_are_preflighted_before_source_writes(tmp_path: Path) -> None:
    init = ProjectInitializer()
    plan = init.plan(tmp_path)
    (tmp_path / ".gitignore").write_text("concurrent work\n")
    with pytest.raises(InitError, match="did not complete"):
        init.apply(plan)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".gitignore"]


def test_plan_model_copy_cannot_write_an_unsupported_file(tmp_path: Path) -> None:
    init = ProjectInitializer()
    plan = init.plan(tmp_path)
    forged = InitChange(path="AGENTS.md", operation="create", content="changed").model_copy(
        update={"path": "private.txt"}
    )
    with pytest.raises(InitError, match="unsupported path"):
        init.apply(plan.model_copy(update={"changes": [forged]}))
    assert list(tmp_path.iterdir()) == []


def test_plan_model_copy_revalidates_nested_types_without_input_disclosure(tmp_path: Path) -> None:
    init = ProjectInitializer()
    plan = init.plan(tmp_path)
    forged = plan.changes[0].model_copy(update={"operation": "PRIVATE-INVALID"})
    with pytest.raises(InitError, match="invalid initialization plan") as caught:
        init.apply(plan.model_copy(update={"changes": [forged]}))
    assert "PRIVATE-INVALID" not in str(caught.value)


def test_duplicate_plan_targets_are_refused(tmp_path: Path) -> None:
    init = ProjectInitializer()
    plan = init.plan(tmp_path)
    with pytest.raises(InitError, match="repeats"):
        init.apply(plan.model_copy(update={"changes": [plan.changes[0], plan.changes[0]]}))


@pytest.mark.parametrize("name", ["AGENTS.md", "agentstack.yaml", ".mcp.json", ".gitignore"])
def test_generated_file_symlinks_are_not_followed(tmp_path: Path, name: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("outside private content")
    (root / name).symlink_to(outside)
    with pytest.raises(InitError, match=r"regular|linked"):
        ProjectInitializer().plan(root)
    assert outside.read_text() == "outside private content"


def test_fifo_metadata_is_rejected_without_opening_it(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "AGENTS.md")
    with pytest.raises(InitError, match="not a regular file"):
        ProjectInitializer().plan(tmp_path)


def test_byte_bounds_reject_oversized_metadata(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * (init_io.MAX_BYTES + 1))
    with pytest.raises(InitError, match="byte limit"):
        ProjectInitializer().plan(tmp_path)


def test_symlinked_managed_directory_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    init = ProjectInitializer()
    plan = init.plan(root)
    (root / ".agentstack").symlink_to(outside, target_is_directory=True)
    with pytest.raises(InitError, match="did not complete"):
        init.apply(plan)
    assert list(outside.iterdir()) == []
    assert not (root / "AGENTS.md").exists()


def test_special_lock_entry_is_refused_without_hanging(tmp_path: Path) -> None:
    (tmp_path / ".agentstack").mkdir()
    os.mkfifo(tmp_path / ".agentstack/init.lock")
    init = ProjectInitializer()
    with pytest.raises(InitError, match="did not complete"):
        init.apply(init.plan(tmp_path))
    assert not (tmp_path / "AGENTS.md").exists()


def test_failed_atomic_publication_keeps_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    (tmp_path / "AGENTS.md").write_text("my custom rules\n")
    before = (tmp_path / "AGENTS.md").read_bytes()

    def interrupted(*args: object, **kwargs: object) -> None:
        raise OSError("simulated write failure")

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(InitError, match="0 files published"):
        init.apply(init.plan(tmp_path))
    assert (tmp_path / "AGENTS.md").read_bytes() == before
    assert not list(tmp_path.glob(".agentstack-init-*"))


def test_replacing_existing_instructions_preserves_private_mode(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("private rules\n")
    (tmp_path / "AGENTS.md").chmod(0o600)
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    assert stat.S_IMODE((tmp_path / "AGENTS.md").stat().st_mode) == 0o600
