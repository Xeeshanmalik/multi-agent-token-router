"""A content fingerprint of a git working tree, to detect a reviewer that changed files."""

import hashlib
import time
from collections.abc import Callable
from pathlib import Path

from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git

_MAX_ENTRIES = 20_000
_CHUNK = 1 << 20


class FingerprintError(RuntimeError):
    """The tree could not be fingerprinted; callers must fail closed."""


def _git(path: Path, args: list[str], timeout_s: float) -> bytes:
    try:
        done = git(path, *args, timeout_s=timeout_s)
    except (OSError, WorkspaceError) as exc:
        raise FingerprintError(f"git {args[0]} failed ({type(exc).__name__})") from exc
    return done.stdout.encode("utf-8", errors="surrogateescape")


def _paths(status: bytes) -> list[str]:
    """Paths named by `git status --porcelain=v1 -z`, including both sides of a rename."""
    fields = status.decode("utf-8", errors="surrogateescape").split("\0")
    paths: list[str] = []
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if not entry:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC" or entry[1] in "RC":
            if index < len(fields) and fields[index]:
                paths.append(fields[index])
            index += 1
    return paths


def _hash_file(update: Callable[[bytes], object], root: Path, rel: str, deadline: float) -> None:
    target = root / rel
    update(rel.encode("utf-8", errors="surrogateescape") + b"\0")
    try:
        if time.monotonic() >= deadline:
            raise FingerprintError("deadline reached while fingerprinting files")
        if target.exists() or target.is_symlink():
            update(str(target.lstat().st_mode).encode() + b"\0")
        if target.is_symlink():
            update(b"link:" + str(target.readlink()).encode("utf-8", errors="replace"))
        elif target.is_file():
            with target.open("rb") as handle:
                while chunk := handle.read(_CHUNK):
                    if time.monotonic() >= deadline:
                        raise FingerprintError("deadline reached while fingerprinting files")
                    update(chunk)
        else:
            update(b"absent")
    except OSError as exc:
        raise FingerprintError(f"cannot read {rel} ({type(exc).__name__})") from exc


def tree_fingerprint(path: Path, *, timeout_s: float) -> str:
    """Hash HEAD plus the content of every changed or untracked file under `path`."""
    deadline = time.monotonic() + timeout_s

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise FingerprintError("fingerprint deadline reached")
        return value

    head = _git(path, ["rev-parse", "HEAD"], remaining()).strip()
    root = Path(_git(path, ["rev-parse", "--show-toplevel"], remaining()).decode().strip())
    status = _git(path, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], remaining())
    names = sorted(set(_paths(status)))
    if len(names) > _MAX_ENTRIES:
        raise FingerprintError(f"more than {_MAX_ENTRIES} changed paths")
    digest = hashlib.sha256(head)
    for rel in names:
        _hash_file(digest.update, root, rel, deadline)
    return digest.hexdigest()
