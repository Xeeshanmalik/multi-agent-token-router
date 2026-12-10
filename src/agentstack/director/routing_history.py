"""Bounded baseline-content privacy checks; no historical content enters classifier input."""

import time
from pathlib import Path

from agentstack.contracts import RoutingContext
from agentstack.director.routing_secrets import find_secret_kinds
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git

_FILE_BYTES = 1 << 20
_TOTAL_BYTES = 4 << 20
_PATHS = 512


def check_baseline(context: RoutingContext) -> list[str]:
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
            metadata, _ = entry.split("\t", 1)
            mode, kind, oid = metadata.split()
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
