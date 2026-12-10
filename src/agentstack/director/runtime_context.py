"""Read-only repository discovery and a bounded M3 routing context (no M4 packer)."""

import time
from pathlib import Path

from agentstack.contracts import RoutingContext
from agentstack.workspace.git import git
from agentstack.workspace.state import managed_dir


def repository_root(path: Path) -> Path:
    """Resolve the containing git repository and validate its managed state location."""
    root = Path(git(path, "rev-parse", "--show-toplevel", timeout_s=5).stdout.strip()).resolve()
    managed_dir(root)
    return root


def routing_context(repo: Path, timeout_s: float) -> RoutingContext:
    """Read status and changed paths without writing an index, state or repo-map cache."""
    deadline = time.monotonic() + timeout_s
    status = git(
        repo,
        "--no-optional-locks",
        "status",
        "--porcelain=v1",
        "-z",
        "--",
        ".",
        ":(exclude).agentstack",
        timeout_s=min(timeout_s, 5),
    ).stdout
    fields = iter(status.split("\0"))
    paths: list[str] = []
    for entry in fields:
        if not entry:
            continue
        paths.append(entry[3:])
        if "R" in entry[:2] or "C" in entry[:2]:
            paths.append(next(fields, ""))
    # Privacy receives all changed paths; only classifier text is bounded. No file contents
    # or raw transcripts are added to classification input.
    summary = "\n".join(paths)[:8000]
    return RoutingContext(repo_root=repo, paths=paths, status_summary=summary, deadline=deadline)
