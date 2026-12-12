"""Safe, immutable storage of brief revisions under `.agentstack/briefs/<id>/`.

Directories are opened component by component without following symlinks, and files are
published with a hard link from a fully written, fsynced temporary file, which is atomic and
never overwrites. A revision that already exists must match byte for byte.
"""

import contextlib
import os
import stat
import uuid
from pathlib import Path

from agentstack.contracts import RenderedBrief
from agentstack.workspace.errors import WorkspaceError, validate_task_id
from agentstack.workspace.path_io import open_directory

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class BriefStoreError(RuntimeError):
    """A brief revision could not be stored safely; nothing existing was changed."""


def _open_child(parent: int, name: str) -> int:
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=parent)
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent)
    except OSError as exc:
        raise BriefStoreError(f"{name} must be a real directory, not a link or file") from exc


def _verify_existing(directory: int, name: str, data: bytes) -> None:
    """Raise unless `name` is a regular file holding exactly `data`."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as exc:
        raise BriefStoreError(f"existing brief {name} cannot be read safely") from exc
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise BriefStoreError(f"existing brief {name} is not a regular file")
        if handle.read(len(data) + 1) != data:
            raise BriefStoreError(f"existing brief {name} is corrupt; refusing to replace it")


def _publish(directory: int, name: str, data: bytes) -> None:
    temp = f".tmp-{uuid.uuid4().hex}"
    fd = os.open(
        temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        except FileExistsError:
            _verify_existing(directory, name, data)
        os.fsync(directory)
    finally:
        os.unlink(temp, dir_fd=directory)


def write_revision(project_dir: Path, task_id: str, revision: int, brief: RenderedBrief) -> Path:
    """Store the rendition as `r<revision>-<digest>.md` and return its absolute path."""
    try:
        validate_task_id(task_id)
    except WorkspaceError as exc:
        raise BriefStoreError(str(exc)) from exc
    if not project_dir.is_dir():
        raise BriefStoreError("project directory does not exist")
    root = project_dir.resolve()
    name = f"r{revision}-{brief.content_sha256}.md"
    data = brief.text.encode("utf-8")
    opened = [open_directory(root)]
    try:
        for part in (".agentstack", "briefs", task_id):
            opened.append(_open_child(opened[-1], part))
        if name in os.listdir(opened[-1]):
            _verify_existing(opened[-1], name, data)
        else:
            _publish(opened[-1], name, data)
    finally:
        for fd in reversed(opened):
            os.close(fd)
    return root / ".agentstack" / "briefs" / task_id / name
