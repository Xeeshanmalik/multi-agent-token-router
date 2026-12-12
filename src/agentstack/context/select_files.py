"""Which mapped files may be read, and proof that their contents still match the map."""

import hashlib
from collections.abc import Sequence
from pathlib import Path

from agentstack.contracts import MapFile, StaleContextError
from agentstack.workspace.path_io import read_regular

_MANAGED = frozenset({".agentstack", ".git"})
_MAX_BYTES = 4 << 20


def _inside(root: Path, relative: str) -> bool:
    """True if no component of `relative` is a symlink and it stays under `root`."""
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def readable_files(root: Path, files: Sequence[MapFile]) -> tuple[list[MapFile], list[str]]:
    """Inspected, non-managed, non-symlinked files, plus warnings about what was left out."""
    usable: list[MapFile] = []
    uninspected = linked = 0
    for file in files:
        if _MANAGED.intersection(Path(file.path).parts):
            continue
        if file.parser == "uninspected":
            uninspected += 1
        elif not _inside(root, file.path):
            linked += 1
        else:
            usable.append(file)
    warnings = []
    if uninspected:
        warnings.append(f"{uninspected} uninspected file(s) were not considered")
    if linked:
        warnings.append(f"{linked} symlinked path(s) were not followed")
    return sorted(usable, key=lambda f: f.path), warnings


def verify_digest(root: Path, file: MapFile) -> None:
    """Raise `StaleContextError` unless the file on disk has exactly the mapped content."""
    if not _inside(root, file.path):
        raise StaleContextError(f"{file.path} became a symlink")
    try:
        data = read_regular(root, file.path, _MAX_BYTES)
    except OSError as exc:
        raise StaleContextError(f"{file.path} cannot be read ({type(exc).__name__})") from exc
    if len(data) > _MAX_BYTES or hashlib.sha256(data).hexdigest() != file.content_sha256:
        raise StaleContextError(f"{file.path} changed since it was mapped")
