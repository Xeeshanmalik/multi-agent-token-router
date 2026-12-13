"""Privacy policy, §5.5 rule 1: decide whether a task must stay on the local model.

A task is locked to local when its text or supplied context holds a secret, or when any
supplied or discovered file reference matches `privacy.local_only`, contains a secret, or
cannot be resolved safely inside the repository (traversal, home/env paths, outside symlinks,
loops, unreadable files, or directories and wildcards too large to verify). Uncertainty locks;
it never grants cloud eligibility. Reasons name the rule and source, never the matched text.
"""

import itertools
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.routing_globs import matching_glob
from agentstack.director.routing_history import check_baseline
from agentstack.director.routing_refs import extract_references, is_env_or_home
from agentstack.director.routing_secrets import find_secret_kinds
from agentstack.director.routing_task_history import check_task_history

MAX_FILE_SCAN_BYTES = 1 << 20
MAX_DIR_SCAN_BYTES = 4 << 20
MAX_DIR_ENTRIES = 2000
MAX_WILDCARD_MATCHES = 500
_WILDCARD_CHARS = frozenset("*?[")


@dataclass(frozen=True)
class PrivacyVerdict:
    """Whether routing is locked to local, and redacted reasons why."""

    local_only: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class _Repo:
    roots: tuple[Path, ...]  # resolved root first, then the lexical root as given
    policy: Privacy

    @property
    def root(self) -> Path:
        return self.roots[0]

    def relative(self, path: Path) -> str | None:
        """Return `path` relative to the repository in POSIX form, or None if outside it."""
        for root in self.roots:
            try:
                return path.relative_to(root).as_posix()
            except ValueError:
                continue
        return None


def check_privacy(task_text: str, context: RoutingContext, policy: Privacy) -> PrivacyVerdict:
    """Scan task text, context text and every file reference; lock to local on any doubt."""
    findings: list[str] = []
    if context.privacy_uncertain:
        findings.append("workspace changes cannot be completely inspected for privacy")
    if policy.secret_scan:
        sources = (
            ("task text", task_text),
            ("git status summary", context.status_summary),
            ("repo map excerpt", context.repo_map_excerpt),
        )
        for label, text in sources:
            findings += [f"secret pattern '{kind}' in {label}" for kind in find_secret_kinds(text)]
    lexical_root = Path(os.path.normpath(context.repo_root.absolute()))
    try:
        repo = _Repo((context.repo_root.resolve(strict=True), lexical_root), policy)
    except (OSError, RuntimeError):
        findings.append("repository root could not be resolved")
        return PrivacyVerdict(True, tuple(dict.fromkeys(findings)))
    references = [(p, "context paths") for p in context.paths]
    references += [(r, "task text") for r in extract_references(task_text)]
    for ref, source in references:
        if policy.secret_scan:
            findings += [
                f"secret pattern '{kind}' in path reference" for kind in find_secret_kinds(ref)
            ]
        findings += _check_reference(ref, f"reference in {source}", repo)
    if not findings:
        findings += check_task_history(context, policy)
    if policy.secret_scan and not findings:
        findings += check_baseline(context, policy)
    unique = tuple(dict.fromkeys(findings))
    return PrivacyVerdict(bool(unique), unique)


def _check_reference(ref: str, label: str, repo: _Repo) -> list[str]:
    cleaned = ref.replace("\\", "/")
    if "\x00" in cleaned or is_env_or_home(cleaned):
        return [f"unsafe {label}: home or environment paths cannot be verified"]
    if _WILDCARD_CHARS & set(cleaned):
        return _check_wildcard(cleaned, label, repo)
    given = Path(cleaned)
    candidate = given if given.is_absolute() else repo.root / given
    lexical_rel = repo.relative(Path(os.path.normpath(candidate)))
    if lexical_rel is None:
        return [f"{label} points outside the repository"]
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        return [f"{label} could not be resolved (symlink loop or I/O error)"]
    resolved_rel = repo.relative(resolved)
    if resolved_rel is None:
        return [f"{label} resolves through a symlink outside the repository"]
    findings = [
        f"{label} matches local_only glob '{glob}'"
        for rel in dict.fromkeys((lexical_rel, resolved_rel))
        if (glob := matching_glob(rel, repo.policy.local_only)) is not None
    ]
    if resolved.is_dir():
        findings += _check_directory(resolved, label, repo)
    elif repo.policy.secret_scan and resolved.is_file():
        findings += _scan_file(resolved, label)
    return findings


def _check_wildcard(pattern: str, label: str, repo: _Repo) -> list[str]:
    if Path(pattern).is_absolute() or ".." in pattern.split("/"):
        return [f"unsafe wildcard {label}: absolute or parent-directory patterns"]
    glob = matching_glob(pattern, repo.policy.local_only)
    if glob is not None:
        return [f"wildcard {label} can match local_only glob '{glob}'"]
    try:
        matches = list(itertools.islice(repo.root.glob(pattern), MAX_WILDCARD_MATCHES + 1))
    except (OSError, ValueError, NotImplementedError):
        return [f"wildcard {label} could not be expanded"]
    if len(matches) > MAX_WILDCARD_MATCHES:
        return [f"wildcard {label} matches too many files to verify"]
    findings: list[str] = []
    for match in matches:
        findings += _check_reference(match.relative_to(repo.root).as_posix(), label, repo)
    return findings


def _walk(directory: Path) -> Iterator[Path]:
    for current, dirs, files in os.walk(directory, followlinks=False):
        dirs[:] = [d for d in dirs if d != ".git"]
        base = Path(current)
        for name in itertools.chain(dirs, files):
            yield base / name


def _check_directory(directory: Path, label: str, repo: _Repo) -> list[str]:
    scanned_bytes = 0
    try:
        for count, entry in enumerate(_walk(directory), start=1):
            if count > MAX_DIR_ENTRIES:
                return [f"{label} names a directory too large to verify"]
            rel = repo.relative(entry)
            if rel is not None and (glob := matching_glob(rel, repo.policy.local_only)):
                return [f"{label} names a directory containing local_only glob '{glob}'"]
            if entry.is_symlink():
                if entry.is_dir():
                    return [f"{label} names a directory link that cannot be fully verified"]
                target = repo.relative(entry.resolve(strict=False))
                if target is None:
                    return [f"{label} names a directory with a symlink outside the repository"]
                if glob := matching_glob(target, repo.policy.local_only):
                    return [f"{label} names a directory linking to local_only glob '{glob}'"]
            if repo.policy.secret_scan and entry.is_file():
                scanned_bytes += entry.stat().st_size
                if scanned_bytes > MAX_DIR_SCAN_BYTES:
                    return [f"{label} names a directory too large for complete secret scanning"]
                if findings := _scan_file(entry, label):
                    return findings
    except (OSError, RuntimeError):
        return [f"{label} names a directory that could not be fully read"]
    return []


def _scan_file(path: Path, label: str) -> list[str]:
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_FILE_SCAN_BYTES + 1)
            if len(data) > MAX_FILE_SCAN_BYTES:
                return [f"{label} names a file too large for complete secret scanning"]
            text = data.decode("utf-8", errors="replace")
    except OSError:
        return [f"{label} names a file that could not be read for secret scanning"]
    return [f"secret pattern '{kind}' in file named by {label}" for kind in find_secret_kinds(text)]
