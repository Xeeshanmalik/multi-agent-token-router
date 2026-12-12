"""Bounded, literal-only ripgrep over an explicit list of files.

Only line numbers and which term matched are kept; `--only-matching` means source lines are
never even printed. No configuration file, symlink following, preprocessor or archive search.
"""

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

MAX_OUTPUT_BYTES = 4 << 20
MAX_MATCHES_PER_FILE = 50
MAX_SECONDS = 10.0
_BATCH_FILES = 200
_BATCH_CHARS = 60_000
_FLAGS = (
    "--no-config",
    "--no-follow",
    "--no-search-zip",
    "--no-pre",
    "--no-messages",
    "--fixed-strings",
    "--ignore-case",
    "--only-matching",
    "--with-filename",
    "--line-number",
    "--no-heading",
    "--null",
    "--color=never",
    "--threads=1",
    f"--max-count={MAX_MATCHES_PER_FILE}",
    "--max-filesize=4M",
)


@dataclass
class SearchResult:
    """`hits[path][line]` is the set of terms found on that line."""

    hits: dict[str, dict[int, set[str]]] = field(default_factory=dict)
    searched: bool = True
    truncated: bool = False
    warning: str = ""


def _unsearched(reason: str) -> SearchResult:
    return SearchResult(searched=False, warning=f"{reason}; ranked from map metadata only")


def _batches(paths: Sequence[str]) -> Iterator[list[str]]:
    batch: list[str] = []
    size = 0
    for path in paths:
        if batch and (len(batch) == _BATCH_FILES or size + len(path) > _BATCH_CHARS):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += len(path) + 1
    if batch:
        yield batch


def _kill_group(proc: "subprocess.Popen[bytes]") -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def _run(argv: list[str], cwd: Path, end: float, cap: int) -> tuple[int | None, bytes, bool]:
    """Run once. Returns (exit code or None on timeout, output up to `cap`, truncated)."""
    env = {k: v for k, v in os.environ.items() if k != "RIPGREP_CONFIG_PATH"}
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(  # noqa: S603 - argument array, no shell
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        timed_out = False
        try:
            while proc.poll() is None:
                if os.fstat(out.fileno()).st_size > cap:
                    break
                if time.monotonic() >= end:
                    timed_out = True
                    break
                time.sleep(0.005)
        finally:
            # Do not poll again here: a failing/interrupted poll must not bypass cleanup.
            # A finished leader can also leave descendants in its separate process group.
            _kill_group(proc)
        # Judged from the final size: the process may have finished between two polls.
        truncated = os.fstat(out.fileno()).st_size > cap
        out.seek(0)
        data = out.read(cap)
    return (None if timed_out else proc.returncode), data, truncated


def _parse(data: bytes, terms: frozenset[str], paths: frozenset[str], result: SearchResult) -> None:
    """Add complete `path NUL line:match LF` records; anything else is ignored."""
    position = 0
    while (nul := data.find(b"\0", position)) != -1:
        end = data.find(b"\n", nul)
        if end == -1:
            return
        path = os.fsdecode(data[position:nul])
        number, _, match = data[nul + 1 : end].partition(b":")
        position = end + 1
        term = match.decode("utf-8", errors="replace").lower()
        if path in paths and number.isdigit() and term in terms:
            result.hits.setdefault(path, {}).setdefault(int(number), set()).add(term)


def search(
    root: Path,
    paths: Sequence[str],
    terms: Sequence[str],
    *,
    rg_binary: str,
    deadline: float | None,
) -> SearchResult:
    """Search `paths` (relative to `root`) for literal `terms` within time and output bounds.

    If ripgrep is missing, fails or times out, the result says it did not search, so the caller
    falls back to deterministic metadata ranking instead of using partial matches.
    """
    if not terms:
        return _unsearched("no searchable terms")
    if not paths:
        return SearchResult()
    end = time.monotonic() + MAX_SECONDS
    if deadline is not None:
        end = min(end, deadline)
    result = SearchResult()
    patterns = [arg for term in terms for arg in ("-e", term)]
    known, wanted = frozenset(paths), frozenset(terms)
    remaining = MAX_OUTPUT_BYTES
    for batch in _batches(paths):
        if time.monotonic() >= end:
            return _unsearched("search timed out")
        try:
            code, data, truncated = _run(
                [rg_binary, *_FLAGS, *patterns, "--", *batch], root, end, remaining
            )
        except OSError:
            return _unsearched("ripgrep is unavailable")
        if code is None:
            return _unsearched("search timed out")
        if code not in (0, 1) and not truncated:
            return _unsearched("ripgrep failed")
        _parse(data, wanted, known, result)
        remaining -= len(data)
        if truncated or remaining <= 0:
            result.truncated = True
            result.warning = "search output limit reached; some matches were not considered"
            break
    return result
