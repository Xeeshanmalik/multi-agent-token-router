"""Inspect only history introduced during this task, including net-zero changes/messages."""

import time

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.routing_globs import matching_glob
from agentstack.director.routing_secrets import find_secret_kinds
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.git import git

_COMMITS = 100
_OBJECTS = 512
_BYTES = 1 << 20
_TOTAL = 4 << 20


def check_task_history(context: RoutingContext, policy: Privacy) -> list[str]:
    """Inspect introduced paths/objects; return redacted findings or uncertainty.

    The original tree and current files alone cannot detect an intermediate secret that
    a failed worker committed and then removed. Git history remains visible to a reviewer.
    Every newly reachable task-local object/message is bounded and inspected here.
    """
    if context.base_commit is None:
        return []
    root = context.repo_root.resolve()
    revision = f"{context.base_commit}..HEAD"

    def remaining() -> float:
        budget = 5.0 if context.deadline is None else context.deadline - time.monotonic()
        if budget <= 0:
            raise WorkspaceError("task history inspection deadline reached")
        return min(budget, 5.0)

    try:
        commits = git(
            root, "rev-list", f"--max-count={_COMMITS + 1}", revision, timeout_s=remaining()
        ).stdout.splitlines()
        if len(commits) > _COMMITS:
            return ["too many task-local commits for complete privacy inspection"]
        if not commits:
            return []
        paths: set[str] = set()
        versions: set[str] = set()
        for commit in commits:
            changed = git(
                root,
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "-r",
                "-m",
                "--root",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "-z",
                commit,
                timeout_s=remaining(),
            ).stdout
            changed_paths = sorted({name for name in changed.split("\0") if name})
            paths.update(changed_paths)
            if len(paths) > _OBJECTS:
                return ["too many task-local history paths for complete privacy inspection"]
            if any(matching_glob(name, policy.local_only) for name in paths):
                return ["task-local history touches a local_only path"]
            if policy.secret_scan and any(find_secret_kinds(name) for name in paths):
                return ["secret pattern in task-local changed path metadata"]
            if policy.secret_scan and changed_paths:
                parents = git(
                    root, "rev-list", "--parents", "-n", "1", commit, timeout_s=remaining()
                ).stdout.split()[1:]
                for tree in [commit, *parents]:
                    listing = git(
                        root,
                        "--literal-pathspecs",
                        "ls-tree",
                        "-r",
                        "-z",
                        tree,
                        "--",
                        *changed_paths,
                        timeout_s=remaining(),
                    ).stdout
                    for entry in filter(None, listing.split("\0")):
                        mode, kind, oid = entry.split("\t", 1)[0].split()
                        if kind != "blob" or mode not in ("100644", "100755"):
                            return ["historical links/submodules cannot be fully inspected"]
                        versions.add(oid)
                    if len(versions) > _OBJECTS:
                        return ["too many task-local versions for complete privacy inspection"]
        if not policy.secret_scan:
            return []
        introduced = git(
            root, "rev-list", "--objects", "--no-object-names", revision, timeout_s=remaining()
        ).stdout.splitlines()
        # Reachability alone omits reused original blobs; both sides of each changed path
        # must be inspected even if that object already existed before this task.
        objects = set(introduced) | versions
        if len(objects) > _OBJECTS:
            return ["too many task-local objects for complete privacy inspection"]
        total = 0
        for oid in objects:
            size = int(git(root, "cat-file", "-s", oid, timeout_s=remaining()).stdout)
            total += size
            if size < 0 or size > _BYTES or total > _TOTAL:
                return ["task-local history is too large for complete privacy inspection"]
            content = git(root, "cat-file", "-p", oid, timeout_s=remaining()).stdout
            if len(content.encode("utf-8", errors="surrogateescape")) > _BYTES:
                return ["task-local history content cannot be completely inspected"]
            findings = find_secret_kinds(content)
            if findings:
                return [f"secret pattern '{kind}' in task-local history" for kind in findings]
    except (WorkspaceError, OSError, ValueError):
        return ["task-local history cannot be safely inspected"]
    return []
