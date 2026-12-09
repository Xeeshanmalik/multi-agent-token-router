"""Small `git` runner for the workspace manager: argv lists, no shell, no prompts, no hooks."""

import os
import subprocess
from pathlib import Path

from agentstack.workspace.errors import WorkspaceError

_DROP_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")
IDENTITY = ["-c", "user.name=agentstack", "-c", "user.email=agentstack@localhost"]
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]


def git(
    cwd: Path, *args: str, check: bool = True, timeout_s: float = 120.0
) -> subprocess.CompletedProcess[str]:
    """Run `git <args>` in `cwd`; raise WorkspaceError on failure when `check` is set."""
    env = {k: v for k, v in os.environ.items() if k not in _DROP_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *args],  # noqa: S607
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"git {args[0]} failed: {exc}") from exc
    if check and done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip())[:300]
        raise WorkspaceError(f"git {args[0]} failed: {detail}")
    return done
