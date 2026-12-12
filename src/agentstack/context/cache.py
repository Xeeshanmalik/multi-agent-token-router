"""Descriptor-anchored project map cache with bounded regular-file reads and atomic writes."""

import contextlib
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import ValidationError

from agentstack.context.cache_schema import CACHE_VERSION, CachedFile, CacheDocument, checksum
from agentstack.context.map_identity import canonical_json
from agentstack.workspace.path_io import open_directory

CACHE_PARTS = (".agentstack", "cache")
MAX_CACHE_BYTES = 64 << 20
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class CacheRootError(OSError):
    """The cache path is not an owned real directory or changed during access."""


def _name(head: str) -> str:
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", head) is None:
        raise CacheRootError("invalid cache commit identity")
    return f"repomap-{head}.json"


def cache_path(root: Path, head: str) -> Path:
    """Location of the cache file for a full commit identity."""
    return root.joinpath(*CACHE_PARTS) / _name(head)


@contextmanager
def _cache_dir(root: Path, *, create: bool) -> Iterator[int]:
    opened = [open_directory(root)]
    try:
        for part in CACHE_PARTS:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=opened[-1])
            opened.append(os.open(part, _DIR, dir_fd=opened[-1]))
        yield opened[-1]
        for parent, child, name in zip(opened, opened[1:], CACHE_PARTS, strict=False):
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            original = os.fstat(child)
            if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
                raise CacheRootError("cache directory changed")
    finally:
        for fd in reversed(opened):
            os.close(fd)


def load_cache(root: Path, head: str) -> tuple[dict[str, CachedFile], str | None]:
    """Read bounded metadata through anchored directories, ignoring unsafe/corrupt caches."""
    try:
        name = _name(head)
        with _cache_dir(root, create=False) as directory:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return {}, "repository map cache ignored: not a regular file"
                raw = handle.read(MAX_CACHE_BYTES + 1)
    except FileNotFoundError:
        return {}, None
    except OSError:
        return {}, "repository map cache ignored: unsafe or unreadable cache path"
    if len(raw) > MAX_CACHE_BYTES:
        return {}, "repository map cache ignored: too large"
    try:
        document = CacheDocument.model_validate_json(raw)
    except ValidationError:
        return {}, "repository map cache ignored: corrupt or unsupported"
    if document.head != head:
        return {}, "repository map cache ignored: written for another HEAD"
    if document.checksum != checksum(document.version, document.head, document.files):
        return {}, "repository map cache ignored: checksum mismatch"
    return {f.path: f for f in document.files}, None


def write_cache(root: Path, head: str, files: list[CachedFile]) -> str | None:
    """Replace bounded metadata using directory FDs; parent swaps never redirect writes."""
    document = CacheDocument(
        version=CACHE_VERSION, head=head, files=files, checksum=checksum(CACHE_VERSION, head, files)
    )
    data = canonical_json(document.model_dump(mode="json"))
    if len(data) > MAX_CACHE_BYTES:
        return "repository map cache not written: metadata exceeds cache byte limit"
    try:
        name = _name(head)
        with _cache_dir(root, create=True) as directory:
            temp = f".repomap-{head}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            fd = os.open(
                temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp, dir_fd=directory)
    except OSError:
        return "repository map cache not written: unsafe or unwritable cache directory"
    return None
