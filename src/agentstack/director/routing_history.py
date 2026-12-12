"""Bounded baseline-content privacy checks; no historical content enters classifier input."""

import time
from collections.abc import Callable
from pathlib import Path

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.routing_secrets import find_secret_kinds
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git

_FILE_BYTES = 1 << 20
_TOTAL_BYTES = 4 << 20
_PATHS = 512


def _native_convention(
    root: Path,
    base: str,
    name: str,
    pointer: str,
    policy: Privacy | None,
    remaining: Callable[[], float],
) -> str | None:
    """Validate an exact historical native pointer and its regular raw target."""
    if policy is None or name not in ("CLAUDE.md", "GEMINI.md") or pointer != "AGENTS.md":
        return None
    listing = git(
        root,
        "--literal-pathspecs",
        "ls-tree",
        "-z",
        base,
        "--",
        "AGENTS.md",
        timeout_s=remaining(),
        max_output_bytes=4096,
    ).stdout
    rows = [row for row in listing.split("\0") if row]
    if len(rows) != 1:
        return None
    metadata, target = rows[0].split("\t", 1)
    mode, kind, oid = metadata.split()
    if target != "AGENTS.md" or kind != "blob" or mode not in ("100644", "100755"):
        return None
    size = int(git(root, "cat-file", "-s", oid, timeout_s=remaining()).stdout)
    if not 0 <= size <= _FILE_BYTES:
        return None
    content = git(
        root, "cat-file", "-p", oid, timeout_s=remaining(), max_output_bytes=_FILE_BYTES
    ).stdout
    if len(content.encode("utf-8")) > _FILE_BYTES:
        return None
    from agentstack.director.privacy import check_privacy

    if check_privacy(
        content, RoutingContext(repo_root=root, paths=["AGENTS.md"]), policy
    ).local_only:
        return None
    return content


def check_baseline(context: RoutingContext, policy: Privacy | None = None) -> list[str]:
    """Scan both sides of changed paths by inspecting their immutable original blobs.

    Missing base entries are new files, whose current contents the ordinary scanner checks.
    Old symlinks/submodules, oversized data, failed Git inspection and resource exhaustion
    are uncertainty, never permission for cloud routing.
    """
    if context.base_commit is None:
        return []
    root = context.repo_root.resolve()
    names: set[str] = set()
    for name in context.paths:
        path = Path(name)
        if path.is_absolute():
            try:
                path = path.relative_to(root)
            except ValueError:
                return ["baseline reference is outside the workspace"]
        if ".." in path.parts:
            return ["baseline reference cannot be safely resolved"]
        names.add(path.as_posix())
    if not names:
        return []
    if len(names) > _PATHS:
        return ["too many baseline paths for complete privacy inspection"]

    def remaining() -> float:
        budget = 5.0 if context.deadline is None else context.deadline - time.monotonic()
        if budget <= 0:
            raise WorkspaceError("baseline privacy deadline reached")
        return min(5.0, budget)

    try:
        listing = git(
            root,
            "--literal-pathspecs",
            "ls-tree",
            "-r",
            "-z",
            context.base_commit,
            "--",
            *sorted(names),
            timeout_s=remaining(),
        ).stdout
        entries = [row for row in listing.split("\0") if row]
        if len(entries) > _PATHS:
            return ["too many baseline entries for complete privacy inspection"]
        total = 0
        for entry in entries:
            metadata, name = entry.split("\t", 1)
            mode, kind, oid = metadata.split()
            if kind == "blob" and mode == "120000":
                pointer = git(
                    root, "cat-file", "-p", oid, timeout_s=remaining(), max_output_bytes=4096
                ).stdout
                content = _native_convention(
                    root, context.base_commit, name, pointer, policy, remaining
                )
                if content is None:
                    return ["baseline links/submodules cannot be fully inspected for privacy"]
                total += len(content.encode("utf-8"))
                if total > _TOTAL_BYTES:
                    return ["baseline content is too large for complete privacy inspection"]
                continue
            if kind != "blob" or mode not in ("100644", "100755"):
                return ["baseline links/submodules cannot be fully inspected for privacy"]
            size = int(git(root, "cat-file", "-s", oid, timeout_s=remaining()).stdout)
            total += size
            if size < 0 or size > _FILE_BYTES or total > _TOTAL_BYTES:
                return ["baseline content is too large for complete privacy inspection"]
            content = git(root, "cat-file", "-p", oid, timeout_s=remaining()).stdout
            if len(content.encode("utf-8", errors="surrogateescape")) > _FILE_BYTES:
                return ["baseline content could not be completely inspected"]
            findings = find_secret_kinds(content)
            if findings:
                return [f"secret pattern '{kind}' in baseline file content" for kind in findings]
    except (WorkspaceError, OSError, ValueError):
        return ["baseline content could not be safely inspected"]
    return []
