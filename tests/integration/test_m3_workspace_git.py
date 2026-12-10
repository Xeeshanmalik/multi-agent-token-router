"""WorktreeManager against real temporary git repositories (never a user checkout)."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentstack.contracts import TaskRecord, TaskStatus, WorkspaceHandle
from agentstack.director.orchestration_fingerprint import tree_fingerprint
from agentstack.workspace.errors import MergeConflictError, WorkspaceError
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def git(cwd: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )
    return done.stdout.strip()


def commit(repo: Path, name: str, content: str) -> str:
    (repo / name).write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


def source_status(repo: Path) -> str:
    return git(
        repo, "status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).agentstack"
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = (tmp_path / "source").resolve()
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    commit(root, "a.txt", "one\ntwo\nthree\n")
    return root


@pytest.fixture
def store(repo: Path) -> JsonTaskStore:
    return JsonTaskStore(repo)


@pytest.fixture
def mgr(store: JsonTaskStore) -> WorktreeManager:
    return WorktreeManager(store)


def persist(
    store: JsonTaskStore,
    repo: Path,
    handle: WorkspaceHandle,
    status: TaskStatus = TaskStatus.PASSED,
    **extra: object,
) -> TaskRecord:
    record = TaskRecord(
        id=handle.task_id,
        repo_root=repo,
        status=status,
        created_at=NOW,
        updated_at=NOW,
        text_hash="digest",
        max_usd=3.0,
        workspace=handle,
        # Forged handles are deliberately unverified; ownership must reject them before use.
        verified_fingerprint=(
            tree_fingerprint(handle.path, timeout_s=10)
            if handle.path == repo / ".agentstack/worktrees" / handle.task_id
            else None
        ),
        **extra,  # type: ignore[arg-type]
    )
    store.put(record)
    return record


def prepared(
    mgr: WorktreeManager, store: JsonTaskStore, repo: Path, task_id: str = "t1", **kw: object
) -> WorkspaceHandle:
    handle = mgr.prepare(repo, task_id, readonly=False)
    persist(store, repo, handle, **kw)  # type: ignore[arg-type]
    return handle


# -- prepare --------------------------------------------------------------------------------


def test_prepare_creates_an_owned_worktree_and_leaves_the_source_alone(
    repo: Path, mgr: WorktreeManager
) -> None:
    head = git(repo, "rev-parse", "HEAD")
    handle = mgr.prepare(repo, "t1", readonly=False)
    assert handle.path == repo / ".agentstack" / "worktrees" / "t1"
    assert (handle.branch, handle.base_commit, handle.readonly) == ("agentstack/t1", head, False)
    assert (handle.path / "a.txt").read_text() == "one\ntwo\nthree\n"
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "branch", "--show-current") == "main"
    assert source_status(repo) == ""


def test_readonly_work_uses_a_detached_head(repo: Path, mgr: WorktreeManager) -> None:
    handle = mgr.prepare(repo, "ro", readonly=True)
    assert handle.branch is None
    assert handle.readonly
    detached = git(handle.path, "symbolic-ref", "-q", "HEAD", check=False)
    assert detached == ""
    assert git(repo, "branch", "--list", "agentstack/*") == ""


def test_same_handle_is_reused_across_attempts(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    first = prepared(mgr, store, repo, status=TaskStatus.RUNNING)
    (first.path / "scratch.txt").write_text("previous attempt")
    again = mgr.prepare(repo, "t1", readonly=False)
    assert again == first
    assert (again.path / "scratch.txt").read_text() == "previous attempt"
    with pytest.raises(WorkspaceError, match="read-only"):
        mgr.prepare(repo, "t1", readonly=True)


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".x", "t 1"])
def test_unsafe_task_ids_are_refused(repo: Path, mgr: WorktreeManager, bad: str) -> None:
    with pytest.raises(WorkspaceError, match="invalid task id"):
        mgr.prepare(repo, bad, readonly=False)


def test_existing_foreign_path_is_refused_and_untouched(repo: Path, mgr: WorktreeManager) -> None:
    foreign = repo / ".agentstack" / "worktrees" / "t9"
    foreign.mkdir(parents=True)
    (foreign / "keep.txt").write_text("mine")
    with pytest.raises(WorkspaceError, match="not owned"):
        mgr.prepare(repo, "t9", readonly=False)
    assert (foreign / "keep.txt").read_text() == "mine"


def test_existing_branch_name_is_refused(repo: Path, mgr: WorktreeManager) -> None:
    git(repo, "branch", "agentstack/t5")
    with pytest.raises(WorkspaceError, match="already exists"):
        mgr.prepare(repo, "t5", readonly=False)


def test_symlinked_worktrees_directory_is_refused(
    repo: Path, mgr: WorktreeManager, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".agentstack").mkdir()
    (repo / ".agentstack" / "worktrees").symlink_to(outside)
    with pytest.raises(WorkspaceError):
        mgr.prepare(repo, "t1", readonly=False)
    assert list(outside.iterdir()) == []


def test_non_repository_is_refused(tmp_path: Path, mgr: WorktreeManager) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorkspaceError):
        mgr.prepare(plain, "t1", readonly=False)


# -- merge ----------------------------------------------------------------------------------


def test_merge_brings_the_verified_changes_into_the_source_branch(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    (handle.path / "a.txt").write_text("one\nTWO\nthree\n")
    (handle.path / "new.txt").write_text("fresh\n")
    persist(store, repo, handle)
    mgr.merge(handle)
    assert (repo / "a.txt").read_text() == "one\nTWO\nthree\n"
    assert (repo / "new.txt").read_text() == "fresh\n"
    assert len(git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3  # a merge commit
    assert store.get("t1").status is TaskStatus.MERGED
    assert not handle.path.exists()
    assert git(repo, "branch", "--list", "agentstack/t1") == ""
    assert source_status(repo) == ""


def test_merge_with_no_changes_marks_merged_without_a_commit(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    head = git(repo, "rev-parse", "HEAD")
    handle = prepared(mgr, store, repo)
    mgr.merge(handle)
    assert git(repo, "rev-parse", "HEAD") == head
    assert store.get("t1").status is TaskStatus.MERGED


def test_merge_requires_a_passed_task(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo, status=TaskStatus.RUNNING)
    (handle.path / "new.txt").write_text("x")
    with pytest.raises(WorkspaceError, match="not passed"):
        mgr.merge(handle)
    assert not (repo / "new.txt").exists()
    assert handle.path.exists()


@pytest.mark.parametrize("approved", [None, False])
def test_merge_requires_review_approval_when_review_is_required(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore, approved: bool | None
) -> None:
    handle = prepared(mgr, store, repo, requires_review=True, review_passed=approved)
    (handle.path / "new.txt").write_text("x")
    with pytest.raises(WorkspaceError, match="review"):
        mgr.merge(handle)
    assert not (repo / "new.txt").exists()


def test_merge_succeeds_once_review_is_approved(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo, requires_review=True, review_passed=True)
    (handle.path / "new.txt").write_text("x")
    persist(store, repo, handle, requires_review=True, review_passed=True)
    mgr.merge(handle)
    assert (repo / "new.txt").exists()


def test_merge_reloads_state_so_a_stale_passed_handle_cannot_merge(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    persist(store, repo, handle, status=TaskStatus.FAILED)  # state changed after the handle
    with pytest.raises(WorkspaceError, match="not passed"):
        mgr.merge(handle)


def test_merge_refuses_a_dirty_source_and_preserves_it(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    (handle.path / "new.txt").write_text("x")
    (repo / "a.txt").write_text("my local edit\n")
    (repo / "untracked.txt").write_text("mine\n")
    with pytest.raises(WorkspaceError, match="uncommitted"):
        mgr.merge(handle)
    assert (repo / "a.txt").read_text() == "my local edit\n"
    assert (repo / "untracked.txt").read_text() == "mine\n"
    assert not (repo / "new.txt").exists()


def test_merge_refuses_a_detached_source_head(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    (handle.path / "new.txt").write_text("x")
    git(repo, "checkout", "-q", "--detach")
    with pytest.raises(WorkspaceError, match="detached"):
        mgr.merge(handle)


def test_merge_refuses_a_stale_base(repo: Path, mgr: WorktreeManager, store: JsonTaskStore) -> None:
    older = git(repo, "rev-parse", "HEAD")
    commit(repo, "later.txt", "later\n")
    handle = prepared(mgr, store, repo)  # based on the newer commit
    (handle.path / "new.txt").write_text("x")
    git(repo, "reset", "-q", "--hard", older)  # the source no longer contains the base
    with pytest.raises(WorkspaceError, match="base commit"):
        mgr.merge(handle)
    assert git(repo, "rev-parse", "HEAD") == older
    assert not (repo / "new.txt").exists()


def test_merge_still_works_when_the_source_moved_forward_without_conflict(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    (handle.path / "new.txt").write_text("task\n")
    persist(store, repo, handle)
    commit(repo, "other.txt", "someone else\n")
    mgr.merge(handle)
    assert (repo / "new.txt").exists()
    assert (repo / "other.txt").exists()


def test_merge_conflict_preserves_the_source_and_keeps_the_task_diff(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    (handle.path / "a.txt").write_text("one\ntask change\nthree\n")
    persist(store, repo, handle)
    tip = commit(repo, "a.txt", "one\nsource change\nthree\n")
    with pytest.raises(MergeConflictError):
        mgr.merge(handle)
    assert git(repo, "rev-parse", "HEAD") == tip
    assert (repo / "a.txt").read_text() == "one\nsource change\nthree\n"
    assert source_status(repo) == ""
    assert git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False) == ""
    assert store.get("t1").status is TaskStatus.PASSED
    assert handle.path.exists()  # diagnosis stays possible


def test_readonly_work_cannot_be_merged(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = mgr.prepare(repo, "ro", readonly=True)
    persist(store, repo, handle)
    with pytest.raises(WorkspaceError, match="nothing to merge"):
        mgr.merge(handle)


# -- discard and foreign paths --------------------------------------------------------------


def test_discard_removes_only_the_selected_task(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    one = prepared(mgr, store, repo, "t1")
    two = prepared(mgr, store, repo, "t2")
    (one.path / "dirty.txt").write_text("uncommitted work")
    mgr.discard(one)
    assert not one.path.exists()
    assert git(repo, "branch", "--list", "agentstack/t1") == ""
    assert two.path.exists()
    assert git(repo, "branch", "--list", "agentstack/t2") != ""
    assert (repo / "a.txt").read_text() == "one\ntwo\nthree\n"
    assert store.get("t1").status is TaskStatus.DISCARDED
    assert store.get("t2").status is TaskStatus.PASSED
    with pytest.raises(WorkspaceError, match="already discarded"):
        mgr.discard(one)


def test_discard_of_readonly_worktree_removes_it(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = mgr.prepare(repo, "ro", readonly=True)
    persist(store, repo, handle)
    mgr.discard(handle)
    assert not handle.path.exists()


def test_forged_handle_pointing_at_a_foreign_directory_is_refused(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore, tmp_path: Path
) -> None:
    real = prepared(mgr, store, repo)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("precious")
    forged = real.model_copy(update={"path": foreign})
    with pytest.raises(WorkspaceError, match="does not match"):
        mgr.discard(forged)
    with pytest.raises(WorkspaceError):
        mgr.merge(forged)
    assert (foreign / "keep.txt").read_text() == "precious"
    assert real.path.exists()


def test_handle_naming_the_source_checkout_is_never_removed(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    real = prepared(mgr, store, repo)
    forged = real.model_copy(update={"path": repo})
    persist(store, repo, forged)  # even a persisted record cannot make the original removable
    with pytest.raises(WorkspaceError, match="managed path"):
        mgr.discard(forged)
    assert (repo / "a.txt").exists()
    assert (repo / ".git").exists()


def test_handle_with_a_different_base_commit_is_refused(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    real = prepared(mgr, store, repo)
    forged = real.model_copy(update={"base_commit": "0" * 40})
    with pytest.raises(WorkspaceError, match="does not match"):
        mgr.merge(forged)


def test_unknown_task_raises_key_error(repo: Path, mgr: WorktreeManager) -> None:
    handle = mgr.prepare(repo, "ghost", readonly=False)  # never persisted in the store
    with pytest.raises(KeyError):
        mgr.discard(handle)
    assert handle.path.exists()


def test_task_without_a_persisted_workspace_is_refused(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = mgr.prepare(repo, "t1", readonly=False)
    store.put(
        TaskRecord(
            id="t1", repo_root=repo, created_at=NOW, updated_at=NOW, text_hash="d", max_usd=1.0
        )
    )
    with pytest.raises(WorkspaceError, match="does not match"):
        mgr.discard(handle)
    assert handle.path.exists()


def test_worktree_removed_behind_our_back_is_not_trusted(
    repo: Path, mgr: WorktreeManager, store: JsonTaskStore
) -> None:
    handle = prepared(mgr, store, repo)
    git(repo, "worktree", "remove", "--force", str(handle.path))
    with pytest.raises(WorkspaceError, match="does not list"):
        mgr.merge(handle)
