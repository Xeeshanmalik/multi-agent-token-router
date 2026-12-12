"""Safe, bounded, deterministic repository inventory (B1).

Git runs only through the M3 safe runner (hooks, fsmonitor, filters and diff programs
neutralized) with `--no-optional-locks`, so listing never writes the index. Files are read with
`O_NOFOLLOW` after checking that no ancestor directory is a symlink; anything that cannot be
read safely is reported with a reason instead of being followed.
"""

import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agentstack.context.map_errors import RepositoryMapError
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git
from agentstack.workspace.path_io import DIRECTORY_FLAGS, open_directory

MANAGED_PREFIX = ".agentstack/"
DEFAULT_GIT_TIMEOUT_S = 120.0
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
BINARY_SNIFF_BYTES = 8192
MAX_GIT_OUTPUT_BYTES = 8 << 20


@dataclass(frozen=True)
class FileRead:
    """One inventory entry: bytes read safely, or the reason they were not."""

    path: str
    data: bytes | None
    skipped_reason: str | None


def remaining(deadline: float | None) -> float:
    """Seconds left before `deadline` (monotonic), or the default Git timeout without one."""
    if deadline is None:
        return DEFAULT_GIT_TIMEOUT_S
    return deadline - time.monotonic()


def expired(deadline: float | None) -> bool:
    """True once the absolute monotonic `deadline` has passed."""
    return deadline is not None and time.monotonic() >= deadline


def _git(root: Path, deadline: float | None, *args: str) -> str:
    budget = remaining(deadline)
    if budget <= 0:
        raise RepositoryMapError("deadline reached before Git inventory")
    try:
        return git(
            root,
            "--no-optional-locks",
            *args,
            timeout_s=budget,
            max_output_bytes=MAX_GIT_OUTPUT_BYTES,
        ).stdout
    except WorkspaceError as exc:
        raise RepositoryMapError(f"Git inventory failed safely: {exc}") from exc


def resolve_root(repo: Path, deadline: float | None) -> Path:
    """Resolve `repo` and require it to be the top level of a non-bare Git worktree."""
    try:
        root = repo.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RepositoryMapError("repository root cannot be resolved") from exc
    if not root.is_dir():
        raise RepositoryMapError("repository root is not a directory")
    top = _git(root, deadline, "rev-parse", "--show-toplevel").strip()
    try:
        same = Path(top).resolve(strict=True) == root
    except (OSError, RuntimeError):
        same = False
    if not same:
        raise RepositoryMapError("path is not the top level of a Git worktree")
    return root


def head_commit(root: Path, deadline: float | None) -> str:
    """Return the full HEAD commit id; an unborn HEAD cannot be mapped."""
    try:
        out = _git(root, deadline, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").strip()
    except RepositoryMapError as exc:
        raise RepositoryMapError("HEAD does not name a commit (unborn or invalid)") from exc
    if not _COMMIT.fullmatch(out):
        raise RepositoryMapError("HEAD does not name a commit (unborn or invalid)")
    return out


def canonical(path: str) -> bool:
    """True for a canonical, repository-relative POSIX path that is valid UTF-8."""
    pure = PurePosixPath(path)
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return (
        bool(path)
        and path != "."
        and not pure.is_absolute()
        and ".." not in pure.parts
        and "\\" not in path
        and "\0" not in path
        and pure.as_posix() == path
    )


def list_paths(root: Path, deadline: float | None) -> tuple[list[str], list[str]]:
    """Return sorted tracked and non-ignored untracked paths, plus warnings for rejected ones.

    Managed `.agentstack/` artifacts are excluded.
    """
    out = _git(root, deadline, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    paths: set[str] = set()
    warnings: list[str] = []
    for raw in out.split("\0"):
        if not raw or raw.startswith(MANAGED_PREFIX):
            continue
        if canonical(raw):
            paths.add(raw)
        else:
            warnings.append("skipped a path that is not canonical UTF-8")
    return sorted(paths), warnings


def _ancestor_problem(root: Path, rel: str) -> str | None:
    current = root
    for part in PurePosixPath(rel).parts[:-1]:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except OSError:
            return "parent directory missing"
        if stat.S_ISLNK(mode):
            return "path passes through a symlinked directory"
        if not stat.S_ISDIR(mode):
            return "parent is not a directory"
    return None


def _symlink_reason(root: Path, full: Path) -> str:
    try:
        target = full.resolve(strict=False)
        target.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return "symlink outside the repository"
    return "symlink inside the repository (not followed)"


def read_file(root: Path, rel: str, max_bytes: int) -> FileRead | None:
    """Read `rel` safely within `max_bytes`; None if it no longer exists (deleted)."""
    if not canonical(rel):
        return FileRead(rel, None, "path is not canonical")
    problem = _ancestor_problem(root, rel)
    if problem is not None:
        return FileRead(rel, None, problem)
    directories: list[int] = []
    try:
        directories.append(open_directory(root))
        parts = PurePosixPath(rel).parts
        for part in parts[:-1]:
            directories.append(os.open(part, DIRECTORY_FLAGS, dir_fd=directories[-1]))
        info = os.stat(parts[-1], dir_fd=directories[-1], follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            return FileRead(rel, None, _symlink_reason(root, root / rel))
        if stat.S_ISDIR(info.st_mode):
            return FileRead(rel, None, "directory or submodule")
        if not stat.S_ISREG(info.st_mode):
            return FileRead(rel, None, "not a regular file")
        if info.st_size > max_bytes:
            return FileRead(rel, None, "file exceeds the per-file byte limit")
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directories[-1])
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
                info.st_dev,
                info.st_ino,
            ):
                return FileRead(rel, None, "file changed while being inspected")
            data = handle.read(max_bytes + 1)
    except FileNotFoundError:
        return None
    except OSError:
        return FileRead(rel, None, "file cannot be opened safely")
    finally:
        for directory in reversed(directories):
            os.close(directory)
    if len(data) > max_bytes:
        return FileRead(rel, None, "file exceeds the per-file byte limit")
    return FileRead(rel, data, None)


def is_binary(data: bytes) -> bool:
    """True if the leading bytes contain NUL, the usual binary signal."""
    return b"\0" in data[:BINARY_SNIFF_BYTES]
