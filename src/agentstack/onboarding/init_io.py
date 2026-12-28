"""Bounded, descriptor-anchored reads and guarded project-local initialization writes."""

import contextlib
import fcntl
import hashlib
import os
import stat
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agentstack.contracts import InitChange, InitPlan, InitResult
from agentstack.workspace.path_io import DIRECTORY_FLAGS, open_directory

MAX_BYTES = 128 << 10
PROJECT_FILES = frozenset(
    {"agentstack.yaml", "AGENTS.md", "CLAUDE.md", "GEMINI.md", ".mcp.json", ".gitignore"}
)
LAUNCHER_FILES = frozenset(
    {".agentstack/launchers/macos-quick-action.sh", ".agentstack/launchers/raycast-agentstack.sh"}
)


class InitError(RuntimeError):
    """Initialization cannot proceed safely; unrelated files are never overwritten."""


@dataclass(frozen=True)
class Existing:
    """A bounded current leaf entry, read without following links."""

    kind: str
    digest: str | None = None
    data: bytes | None = None
    target: str | None = None
    mode: int = 0


def canonical_root(root: Path) -> Path:
    """Require an existing project directory and retain its canonical absolute location."""
    try:
        resolved = root.resolve(strict=True)
        fd = open_directory(resolved)
        os.close(fd)
        return resolved
    except (OSError, ValueError, RuntimeError) as exc:
        raise InitError("project root must be an existing real directory") from exc


def _parts(relative: str) -> tuple[str, ...]:
    parts = Path(relative).parts
    if (
        not parts
        or Path(relative).is_absolute()
        or any(p in (".", "..") for p in parts)
        or "\\" in relative
        or "\0" in relative
    ):
        raise InitError("initialization path must be canonical and project-relative")
    if Path(relative).as_posix() != relative:
        raise InitError("initialization path must be canonical and project-relative")
    return parts


@contextmanager
def parent_fd(root: int, relative: str, *, create: bool = False) -> Iterator[tuple[int, str]]:
    """Anchor every parent and detect replacement before returning success."""
    parts = _parts(relative)
    opened: list[int] = []
    parent = root
    try:
        for name in parts[:-1]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=parent)
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
            opened.append(child)
            parent = child
        yield parent, parts[-1]
        previous = root
        for child, name in zip(opened, parts[:-1], strict=True):
            current, pinned = os.stat(name, dir_fd=previous, follow_symlinks=False), os.fstat(child)
            if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                raise InitError("initialization parent directory changed")
            previous = child
    finally:
        for fd in reversed(opened):
            os.close(fd)


def inspect_at(root: int, relative: str) -> Existing:
    """Inspect one bounded leaf; links are metadata only, never followed."""
    try:
        with parent_fd(root, relative) as (directory, name):
            try:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return Existing("missing")
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(name, dir_fd=directory)
                digest = hashlib.sha256(b"symlink\0" + os.fsencode(target)).hexdigest()
                return Existing("symlink", digest=digest, target=target)
            if not stat.S_ISREG(info.st_mode):
                raise InitError("initialization input is not a regular file")
            if info.st_size > MAX_BYTES:
                raise InitError("initialization input exceeds byte limit")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as handle:
                actual = os.fstat(handle.fileno())
                if not stat.S_ISREG(actual.st_mode) or (actual.st_dev, actual.st_ino) != (
                    info.st_dev,
                    info.st_ino,
                ):
                    raise InitError("initialization input changed while reading")
                data = handle.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise InitError("initialization input exceeds byte limit")
            return Existing(
                "file", hashlib.sha256(data).hexdigest(), data=data, mode=info.st_mode & 0o777
            )
    except FileNotFoundError:
        return Existing("missing")
    except OSError as exc:
        raise InitError("initialization input cannot be inspected safely") from exc


def inspect(root: Path, relative: str) -> Existing:
    """Read-only leaf inspection with no directory, lock or artifact creation."""
    fd = open_directory(root)
    try:
        return inspect_at(fd, relative)
    finally:
        os.close(fd)


def text(existing: Existing) -> str:
    """Decode a bounded regular input without exposing bytes in an error."""
    if existing.kind != "file" or existing.data is None:
        raise InitError("expected a regular UTF-8 project file")
    try:
        return existing.data.decode("utf-8")
    except UnicodeError as exc:
        raise InitError("project metadata is not valid UTF-8") from exc


def change(path: str, previous: Existing, content: str) -> InitChange:
    """Prepare one exact-byte-bound create/replace, or retain an identical file."""
    if previous.kind == "symlink":
        raise InitError(f"refusing linked generated file: {path}")
    if previous.kind == "file" and previous.data == content.encode("utf-8"):
        return InitChange(path=path, operation="preserve", before_sha256=previous.digest)
    return InitChange(
        path=path,
        operation="create" if previous.kind == "missing" else "replace",
        before_sha256=previous.digest,
        content=content,
    )


@contextmanager
def _lock(root: int) -> Iterator[None]:
    with contextlib.suppress(FileExistsError):
        os.mkdir(".agentstack", 0o700, dir_fd=root)
    managed = os.open(".agentstack", DIRECTORY_FLAGS, dir_fd=root)
    try:
        fd = os.open(
            "init.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=managed,
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise InitError("initialization lock is not a regular file")
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise InitError("initialization lock timed out") from None
                    time.sleep(0.02)
            yield
        finally:
            os.close(fd)
    finally:
        os.close(managed)


def _validate_change(item: InitChange) -> None:
    if item.path not in PROJECT_FILES | LAUNCHER_FILES:
        raise InitError("initialization plan contains an unsupported path")
    _parts(item.path)
    if item.operation in ("create", "replace"):
        if item.content is None or item.target is not None:
            raise InitError("regular generated changes require only content")
        if len(item.content.encode("utf-8")) > MAX_BYTES:
            raise InitError("generated content exceeds byte limit")
        if item.executable != (item.path in LAUNCHER_FILES):
            raise InitError("executable mode is reserved for generated launchers")
    elif item.operation == "symlink":
        if (
            item.path not in {"CLAUDE.md", "GEMINI.md"}
            or item.target != "AGENTS.md"
            or item.content is not None
            or item.executable
        ):
            raise InitError("only missing convention links may be generated")
    elif item.content is not None or item.target is not None or item.executable:
        raise InitError("preserved files cannot carry replacement content")


def _preflight(root: int, changes: list[InitChange]) -> None:
    for item in changes:
        previous = inspect_at(root, item.path)
        if previous.digest != item.before_sha256:
            raise InitError("initialization plan is stale; plan again")
        if item.operation in ("create", "symlink") and previous.kind != "missing":
            raise InitError("initialization create target already exists")
        if item.operation == "replace" and previous.kind != "file":
            raise InitError("initialization replacement is not a regular file")


def _publish(root: int, item: InitChange) -> None:
    with parent_fd(root, item.path, create=True) as (directory, name):
        temporary = f".agentstack-init-{uuid.uuid4().hex}"
        try:
            if item.operation == "symlink":
                assert item.target is not None  # noqa: S101
                os.symlink(item.target, temporary, dir_fd=directory)
            else:
                current = inspect_at(root, item.path)
                mode = (
                    current.mode if current.kind == "file" else 0o755 if item.executable else 0o644
                )
                if item.executable:
                    mode |= stat.S_IXUSR
                fd = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    mode,
                    dir_fd=directory,
                )
                with os.fdopen(fd, "wb") as handle:
                    assert item.content is not None  # noqa: S101
                    handle.write(item.content.encode("utf-8"))
                    handle.flush()
                    os.fsync(handle.fileno())
            # Recheck the target after writing the temporary file; rename never follows it.
            previous = inspect_at(root, item.path)
            if previous.digest != item.before_sha256:
                raise InitError("initialization target changed before publication")
            if item.operation in ("create", "symlink"):
                os.link(
                    temporary,
                    name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
            else:
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=directory)


def apply_plan(plan: InitPlan, *, allowed: frozenset[str]) -> InitResult:
    """Preflight all conflicts, lock and recheck, then atomically publish each supported file."""
    try:
        plan = InitPlan.model_validate_json(plan.model_dump_json())
    except ValueError as exc:
        raise InitError("invalid initialization plan") from exc
    if not plan.root.is_absolute() or ".." in plan.root.parts:
        raise InitError("plan root must be canonical and absolute")
    if len({item.path for item in plan.changes}) != len(plan.changes):
        raise InitError("initialization plan repeats a target")
    for item in plan.changes:
        _validate_change(item)
        if item.path not in allowed:
            raise InitError("initialization plan is outside this installer's ownership")
    fd = open_directory(plan.root)
    written: list[str] = []
    try:
        _preflight(fd, plan.changes)
        with _lock(fd):
            _preflight(fd, plan.changes)
            for item in plan.changes:
                if item.operation != "preserve":
                    _publish(fd, item)
                    written.append(item.path)
    except (OSError, InitError) as exc:
        raise InitError(
            f"initialization did not complete ({len(written)} files published); plan again"
        ) from exc
    finally:
        os.close(fd)
    return InitResult(
        root=plan.root,
        written=written,
        preserved=[i.path for i in plan.changes if i.operation == "preserve"],
        warnings=plan.warnings,
    )
