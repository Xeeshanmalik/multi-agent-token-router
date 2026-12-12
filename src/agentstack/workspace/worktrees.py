"""`WorktreeManager`: owned task worktrees, and guarded merge and discard.

Every task gets `<repo>/.agentstack/worktrees/<id>` (branch `agentstack/<id>`, or a detached
HEAD for read-only work). Nothing reaches the source checkout until `merge`. Each mutation
reloads the persisted task and checks that the handle matches it, that the path is the managed
path, and that git still lists it as that task's worktree, so foreign paths are never touched.
"""

from datetime import UTC, datetime
from pathlib import Path

from agentstack.contracts import TaskRecord, TaskStatus, TaskStore, WorkspaceHandle
from agentstack.director.context_artifacts import check_artifact
from agentstack.director.orchestration_fingerprint import FingerprintError, tree_fingerprint
from agentstack.director.orchestration_fingerprint import _paths as status_paths
from agentstack.workspace.errors import MergeConflictError, WorkspaceError, validate_task_id
from agentstack.workspace.git import IDENTITY, SAFE, git
from agentstack.workspace.locking import FileLock
from agentstack.workspace.state import managed_dir

_SOURCE_PATHSPEC = ["--", ".", ":(exclude).agentstack"]


def _branch_for(task_id: str) -> str:
    return f"agentstack/{task_id}"


def _toplevel(repo: Path) -> Path:
    """Return the canonical top level of the git repository containing `repo`."""
    if not repo.is_dir():
        raise WorkspaceError(f"not a directory: {repo}")
    return Path(git(repo, "rev-parse", "--show-toplevel").stdout.strip()).resolve()


def _managed_path(root: Path, task_id: str) -> Path:
    """Return the managed worktree path, refusing symlinked `.agentstack` or `worktrees`."""
    parent = managed_dir(root) / "worktrees"
    if parent.is_symlink():
        raise WorkspaceError(".agentstack/worktrees must be a real directory")
    return parent / task_id


def _registered(root: Path) -> dict[Path, str | None]:
    """Map every worktree git lists for `root` to its branch ref (None when detached)."""
    out = git(root, "worktree", "list", "--porcelain").stdout
    found: dict[Path, str | None] = {}
    current: Path | None = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            current = Path(line.removeprefix("worktree ")).resolve()
            found[current] = None
        elif line.startswith("branch ") and current is not None:
            found[current] = line.removeprefix("branch ")
    return found


class WorktreeManager:
    """Creates, merges and discards owned worktrees. Satisfies `contracts.WorkspaceManager`."""

    def __init__(self, store: TaskStore) -> None:
        self._store = store

    # -- ownership ------------------------------------------------------------------------

    def _owned_record(self, handle: WorkspaceHandle) -> TaskRecord:
        """Return the persisted task if `handle` is exactly its managed, registered worktree."""
        validate_task_id(handle.task_id)
        record = self._store.get(handle.task_id)
        if record.workspace != handle:
            raise WorkspaceError("workspace handle does not match the persisted task")
        if record.status in (TaskStatus.MERGED, TaskStatus.DISCARDED):
            raise WorkspaceError(f"task is already {record.status.value}")
        root = _toplevel(handle.repo_root)
        expected = _managed_path(root, handle.task_id)
        if handle.repo_root != root or handle.path != expected or expected.resolve() != expected:
            raise WorkspaceError("workspace path is not the managed path for this task")
        want = None if handle.branch is None else f"refs/heads/{handle.branch}"
        if handle.branch not in (None, _branch_for(handle.task_id)):
            raise WorkspaceError("workspace branch is not the managed branch for this task")
        if _registered(root).get(expected, "missing") != want:
            raise WorkspaceError("git does not list this task's managed worktree")
        return record

    # -- prepare --------------------------------------------------------------------------

    def prepare(self, repo: Path, task_id: str, readonly: bool) -> WorkspaceHandle:
        """Create the task worktree at HEAD, or return the existing handle for this task."""
        validate_task_id(task_id)
        root = _toplevel(repo)
        path = _managed_path(root, task_id)
        try:
            record = self._store.get(task_id)
        except KeyError:
            record = None
        if record is not None and record.workspace is not None:
            self._owned_record(record.workspace)
            if record.workspace.readonly != readonly:
                raise WorkspaceError("existing workspace has a different read-only setting")
            return record.workspace
        if path.exists() or path.is_symlink():
            raise WorkspaceError(f"path exists and is not owned by task {task_id}")
        branch = _branch_for(task_id)
        if (
            git(root, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode
            == 0
        ):
            raise WorkspaceError(f"branch {branch} already exists")
        base = git(root, "rev-parse", "HEAD").stdout.strip()
        if git(root, "ls-files", "--", ".agentstack").stdout:
            raise WorkspaceError("managed .agentstack artifacts must not be tracked source")
        path.parent.mkdir(parents=True, exist_ok=True)
        if readonly:
            git(root, "worktree", "add", "--detach", str(path), base)
        else:
            git(root, "worktree", "add", "-b", branch, str(path), base)
        return WorkspaceHandle(
            task_id=task_id,
            repo_root=root,
            path=path,
            branch=None if readonly else branch,
            base_commit=base,
            readonly=readonly,
        )

    # -- merge ----------------------------------------------------------------------------

    def merge(self, handle: WorkspaceHandle) -> None:
        """Merge a passed (and review-approved) task into the source branch, or change nothing."""
        record = self._owned_record(handle)
        if handle.readonly or handle.branch is None:
            raise WorkspaceError("read-only work has nothing to merge")
        if record.status is not TaskStatus.PASSED:
            raise WorkspaceError(f"task is {record.status.value}, not passed")
        if record.requires_review and record.review_passed is not True:
            raise WorkspaceError("task requires an approved review before merge")
        root = handle.repo_root
        with FileLock(managed_dir(root) / "merge.lock"):
            record = self._owned_record(handle)
            if record.status is not TaskStatus.PASSED:
                raise WorkspaceError("task is no longer passed")
            if record.requires_review and record.review_passed is not True:
                raise WorkspaceError("task no longer has approved review")
            self._merge_locked(handle, record)
        self._finish(record, TaskStatus.MERGED)
        self._remove(handle, force_branch=False)

    def _merge_locked(self, handle: WorkspaceHandle, record: TaskRecord) -> None:
        root, wt, branch = handle.repo_root, handle.path, handle.branch or ""
        if git(root, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0:
            raise WorkspaceError("source checkout is on a detached HEAD")
        if git(root, "status", "--porcelain", "--untracked-files=all", *_SOURCE_PATHSPEC).stdout:
            raise WorkspaceError("source checkout has uncommitted changes")
        before = git(root, "rev-parse", "HEAD").stdout.strip()
        if git(
            root, "merge-base", "--is-ancestor", handle.base_commit, before, check=False
        ).returncode:
            raise WorkspaceError("source branch no longer contains the task's base commit")
        self._check_verified(wt, record)
        if git(wt, "ls-files", "--", ".agentstack").stdout:
            raise WorkspaceError("managed artifacts cannot be staged or committed")
        status = git(
            wt, "status", "--porcelain=v1", "-z", "--untracked-files=all", *_SOURCE_PATHSPEC
        ).stdout
        paths = sorted(set(status_paths(status.encode("utf-8", errors="surrogateescape"))))
        for start in range(0, len(paths), 100):
            git(wt, "--literal-pathspecs", "add", "-A", "--", *paths[start : start + 100])
        self._check_verified(wt, record)
        if git(wt, "diff", "--cached", "--quiet", check=False).returncode:
            msg = f"agentstack: task {handle.task_id}"
            git(wt, *IDENTITY, *SAFE, "commit", "--no-verify", "-q", "-m", msg)
        tip = git(wt, "rev-parse", "HEAD").stdout.strip()
        if git(
            wt,
            "log",
            "--format=",
            "--name-only",
            "--full-history",
            f"{handle.base_commit}..{tip}",
            "--",
            ".agentstack",
            max_output_bytes=8 << 20,
        ).stdout.strip():
            raise WorkspaceError("task history contains managed artifacts; refusing merge")
        if git(wt, "merge-base", "--is-ancestor", handle.base_commit, tip, check=False).returncode:
            raise WorkspaceError("task branch no longer descends from its base commit")
        if tip == handle.base_commit:
            return
        msg = f"agentstack: merge task {handle.task_id}"
        done = git(root, *IDENTITY, *SAFE, "merge", "--no-ff", "-m", msg, tip, check=False)
        if done.returncode != 0:
            git(root, "merge", "--abort", check=False)
            restored = git(root, "rev-parse", "HEAD").stdout.strip() == before
            clean = not git(root, "status", "--porcelain", *_SOURCE_PATHSPEC).stdout
            suffix = "" if restored and clean else " (source needs manual review)"
            raise MergeConflictError(f"merge of {branch} conflicted{suffix}")

    # -- discard --------------------------------------------------------------------------

    @staticmethod
    def _check_verified(path: Path, record: TaskRecord) -> None:
        if record.verified_fingerprint is None:
            raise WorkspaceError("task has no verified content fingerprint; rerun verification")
        try:
            owned: tuple[str, ...] = ()
            if record.context is not None and record.context.brief is not None:
                check_artifact(path, record.context.brief)
                owned = (f".agentstack/briefs/{record.id}.md",)
            actual = tree_fingerprint(path, timeout_s=10, owned_artifacts=owned)
        except FingerprintError as exc:
            raise WorkspaceError("verified content fingerprint is unavailable") from exc
        if actual != record.verified_fingerprint:
            raise WorkspaceError("task content changed after verification/review; refusing merge")

    def discard(self, handle: WorkspaceHandle) -> None:
        """Remove exactly this task's managed worktree and branch, then mark it discarded."""
        record = self._owned_record(handle)
        with FileLock(managed_dir(handle.repo_root) / "merge.lock"):
            self._remove(handle, force_branch=True)
        self._finish(record, TaskStatus.DISCARDED)

    # -- helpers --------------------------------------------------------------------------

    def _remove(self, handle: WorkspaceHandle, *, force_branch: bool) -> None:
        root = handle.repo_root
        git(root, "worktree", "remove", "--force", str(handle.path))
        if handle.branch is not None:
            flag = "-D" if force_branch else "-d"
            git(root, "branch", flag, handle.branch)

    def _finish(self, record: TaskRecord, status: TaskStatus) -> None:
        self._store.put(
            record.model_copy(update={"status": status, "updated_at": datetime.now(UTC)})
        )
