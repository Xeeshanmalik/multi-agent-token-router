"""A content fingerprint of a git working tree, to detect a reviewer that changed files."""

import hashlib
import subprocess
from collections.abc import Callable
from pathlib import Path

_MAX_ENTRIES = 20_000
_CHUNK = 1 << 20


class FingerprintError(RuntimeError):
    """The tree could not be fingerprinted; callers must fail closed."""


def _git(path: Path, args: list[str], timeout_s: float) -> bytes:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(path), *args],  # noqa: S607
            capture_output=True,
            timeout=timeout_s,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FingerprintError(f"git {args[0]} failed ({type(exc).__name__})") from exc
    return done.stdout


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


def _hash_file(update: Callable[[bytes], object], root: Path, rel: str) -> None:
    target = root / rel
    update(rel.encode("utf-8", errors="surrogateescape") + b"\0")
    try:
        if target.is_symlink():
            update(b"link:" + str(target.readlink()).encode("utf-8", errors="replace"))
        elif target.is_file():
            with target.open("rb") as handle:
                while chunk := handle.read(_CHUNK):
                    update(chunk)
        else:
            update(b"absent")
    except OSError as exc:
        raise FingerprintError(f"cannot read {rel} ({type(exc).__name__})") from exc


def tree_fingerprint(path: Path, *, timeout_s: float) -> str:
    """Hash HEAD plus the content of every changed or untracked file under `path`."""
    timeout = max(timeout_s, 0.1)
    head = _git(path, ["rev-parse", "HEAD"], timeout).strip()
    root = Path(_git(path, ["rev-parse", "--show-toplevel"], timeout).decode().strip())
    status = _git(path, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], timeout)
    names = sorted(set(_paths(status)))
    if len(names) > _MAX_ENTRIES:
        raise FingerprintError(f"more than {_MAX_ENTRIES} changed paths")
    digest = hashlib.sha256(head)
    for rel in names:
        _hash_file(digest.update, root, rel)
    return digest.hexdigest()
