"""Descriptor-anchored brief delivery and exact-byte seals for owned workspaces."""

import contextlib
import hashlib
import os
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from agentstack.contracts import BriefReference, RenderedBrief
from agentstack.workspace.errors import validate_task_id
from agentstack.workspace.path_io import open_directory

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@contextmanager
def _directories(root: Path, *, create: bool) -> Iterator[int]:
    """Open each owned directory without following links, retaining its parent anchor."""
    opened = [open_directory(root)]
    try:
        for name in (".agentstack", "briefs"):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, mode=0o700, dir_fd=opened[-1])
            opened.append(os.open(name, _DIR, dir_fd=opened[-1]))
        yield opened[-1]
        for parent, child, name in zip(opened, opened[1:], (".agentstack", "briefs"), strict=False):
            actual = os.stat(name, dir_fd=parent, follow_symlinks=False)
            expected = os.fstat(child)
            if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
                raise RuntimeError("brief delivery directory changed")
    finally:
        for fd in reversed(opened):
            os.close(fd)


def artifact_path(root: Path, task_id: str) -> Path:
    """Return the lexical delivery location; I/O always uses anchored descriptors."""
    validate_task_id(task_id)
    return root / ".agentstack" / "briefs" / f"{task_id}.md"


def _read(directory: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise RuntimeError("brief is not a regular file")
        content = handle.read(6001)
    if len(content) > 6000:
        raise RuntimeError("brief exceeds delivery budget")
    content.decode("utf-8")
    return content


def read_brief(path: Path) -> bytes:
    """Read a bounded rendition with every absolute path component anchored."""
    path = path.absolute()
    if ".." in path.parts:
        raise RuntimeError("unsafe brief path")
    opened = [os.open(path.anchor, _DIR)]
    try:
        for component in path.parts[1:-1]:
            opened.append(os.open(component, _DIR, dir_fd=opened[-1]))
        return _read(opened[-1], path.name)
    finally:
        for fd in reversed(opened):
            os.close(fd)


def check_artifact(root: Path, reference: BriefReference) -> None:
    """Refuse delivery whose exact bytes no longer match the adopted reference."""
    validate_task_id(reference.task_id)
    with _directories(root, create=False) as directory:
        content = _read(directory, f"{reference.task_id}.md")
        if hashlib.sha256(content).hexdigest() != reference.content_sha256:
            raise RuntimeError("adopted brief delivery was modified")


def deliver(root: Path, task_id: str, rendered: RenderedBrief) -> Path:
    """Publish through anchored directory FDs; swapped links cannot escape."""
    validate_task_id(task_id)
    name, temporary = f"{task_id}.md", f".delivery-{uuid.uuid4().hex}"
    with _directories(root, create=True) as directory:
        try:
            mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None and not stat.S_ISREG(mode):
            raise RuntimeError("brief delivery target is unsafe")
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(rendered.text.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=directory)
    return artifact_path(root, task_id)
