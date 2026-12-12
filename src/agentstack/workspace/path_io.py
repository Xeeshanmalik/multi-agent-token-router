"""Small directory capability helpers: no pathname ancestor is followed through a link."""

import os
import stat
from pathlib import Path

DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def open_directory(path: Path) -> int:
    """Return an owned directory FD, opening every absolute component without following links."""
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("directory path must be normalized")
    current = os.open(path.anchor, DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:]:
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=current)
            os.close(current)
            current = child
        return current
    except BaseException:
        os.close(current)
        raise


def read_regular(root: Path, relative: str, limit: int) -> bytes:
    """Read bounded bytes with every ancestor anchored; links/special files are refused."""
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(part in (".", "..") for part in parts):
        raise ValueError("file path must be normalized and relative")
    opened = [open_directory(root)]
    try:
        for component in parts[:-1]:
            opened.append(os.open(component, DIRECTORY_FLAGS, dir_fd=opened[-1]))
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=opened[-1])
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OSError("expected a regular file")
            return handle.read(limit + 1)
    finally:
        for directory in reversed(opened):
            os.close(directory)
