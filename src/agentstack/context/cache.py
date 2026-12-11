"""Project-local repository map cache: safe reads and atomic writes (B1).

The cache lives at `.agentstack/cache/repomap-<head>.json` under the repository root. A cache
that is missing, symlinked, oversized, corrupt, of another version, for another HEAD or with a
bad checksum is ignored with a warning. Writes refuse symlinked or non-directory cache roots
and go through an exclusive temp file, fsync and atomic rename. Callers decide whether to write.
"""

import os
import secrets
import stat
from pathlib import Path

from pydantic import ValidationError

from agentstack.context.cache_schema import CACHE_VERSION, CachedFile, CacheDocument, checksum
from agentstack.context.map_identity import canonical_json

CACHE_PARTS = (".agentstack", "cache")
MAX_CACHE_BYTES = 64 << 20


class CacheRootError(OSError):
    """A cache directory is a symlink or not a directory."""


def cache_path(root: Path, head: str) -> Path:
    """Location of the cache file for `head`."""
    return root.joinpath(*CACHE_PARTS) / f"repomap-{head}.json"


def _cache_dir(root: Path, *, create: bool) -> Path:
    """Return the cache directory, creating missing levels only when `create` is set.

    Raises FileNotFoundError for a missing level when not creating, and CacheRootError if any
    level is a symlink or not a directory.
    """
    current = root
    for part in CACHE_PARTS:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            if not create:
                raise
            os.mkdir(current, 0o700)
            continue
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise CacheRootError(f"{'/'.join(CACHE_PARTS)} is not a real directory")
    return current


def load_cache(root: Path, head: str) -> tuple[dict[str, CachedFile], str | None]:
    """Return reusable records by path, plus a warning when an existing cache was ignored."""
    try:
        directory = _cache_dir(root, create=False)
        fd = os.open(
            directory / f"repomap-{head}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
    except FileNotFoundError:
        return {}, None
    except OSError:
        return {}, "repository map cache ignored: unsafe or unreadable cache path"
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return {}, "repository map cache ignored: not a regular file"
        raw = handle.read(MAX_CACHE_BYTES + 1)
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
    """Atomically replace the cache for `head`; return a warning instead of raising on failure."""
    document = CacheDocument(
        version=CACHE_VERSION,
        head=head,
        files=files,
        checksum=checksum(CACHE_VERSION, head, files),
    )
    temp: Path | None = None
    try:
        directory = _cache_dir(root, create=True)
        temp = directory / f".repomap-{head}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical_json(document.model_dump(mode="json")))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, directory / f"repomap-{head}.json")
        temp = None
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        return "repository map cache not written: unsafe or unwritable cache directory"
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return None
