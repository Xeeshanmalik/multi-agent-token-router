"""Independent-review merge-content and Git-config execution regressions."""

from pathlib import Path

import pytest
from test_m3_director_support import fake, git, init_repo, make_env, writes

from agentstack.adapters._common import git_changed_files
from agentstack.contracts import TaskStatus
from agentstack.director.orchestration_fingerprint import tree_fingerprint
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git as managed_git
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager


def test_merge_refuses_files_changed_after_verified_pass(tmp_path: Path) -> None:
    env = make_env(tmp_path, {("local", 1): fake(tmp_path, "local", 1, writes())})
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is TaskStatus.PASSED
    assert record.verified_fingerprint is not None
    assert record.workspace is not None
    (record.workspace.path / "after-review.txt").write_text("never verified\n")
    before = git(env.repo, "rev-parse", "HEAD")
    with pytest.raises(WorkspaceError, match="changed after verification"):
        env.workspaces.merge(record.workspace)
    assert git(env.repo, "rev-parse", "HEAD") == before
    assert not (env.repo / "after-review.txt").exists()


def test_managed_git_neutralizes_hooks_filters_and_fsmonitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = init_repo(tmp_path / "repo")
    (repo / ".gitattributes").write_text("*.txt filter=demo\n")
    (repo / "tracked.txt").write_text("original\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "attributes")
    marker = tmp_path / "executed"
    script = tmp_path / "external-program"
    script.write_text('#!/bin/sh\nprintf invoked >> "$AGENTSTACK_REVIEW_MARKER"\ncat\n')
    script.chmod(0o700)
    monkeypatch.setenv("AGENTSTACK_REVIEW_MARKER", str(marker))
    hook = repo / ".git/hooks/post-checkout"
    hook.write_text(script.read_text())
    hook.chmod(0o700)
    git(repo, "config", "filter.demo.clean", str(script))
    git(repo, "config", "filter.demo.smudge", str(script))
    git(repo, "config", "core.fsmonitor", str(script))
    handle = WorktreeManager(JsonTaskStore(repo)).prepare(repo, "safe", readonly=True)
    (handle.path / "tracked.txt").write_text("changed\n")
    assert "tracked.txt" in managed_git(handle.path, "status", "--porcelain").stdout
    assert "tracked.txt" in git_changed_files(handle.path)
    tree_fingerprint(handle.path, timeout_s=10)
    managed_git(handle.path, "add", "-A")
    assert not marker.exists()


def test_configured_external_merge_driver_is_rejected_before_preparation(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    git(repo, "config", "merge.demo.driver", "unapproved-program %O %A %B")
    with pytest.raises(WorkspaceError, match="external Git merge drivers"):
        WorktreeManager(JsonTaskStore(repo)).prepare(repo, "unsafe", readonly=False)
    assert not (repo / ".agentstack").exists()


def test_fingerprint_file_records_have_unambiguous_boundaries(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    a, b = repo / "a.txt", repo / "b.txt"
    a.write_text("a")
    b.write_text("b")
    before = tree_fingerprint(repo, timeout_s=10)
    old_record = b"b.txt\0" + str(b.stat().st_mode).encode() + b"\0b"
    a.write_bytes(b"a" + old_record)
    b.unlink()
    assert tree_fingerprint(repo, timeout_s=10) != before
