"""Small `git` runner for the workspace manager: argv lists, no shell, no prompts, no hooks."""

import os
import subprocess
import time
from pathlib import Path

from agentstack.workspace.bounded import capture
from agentstack.workspace.config_safety import SAFE as SAFE
from agentstack.workspace.config_safety import driver_overrides
from agentstack.workspace.errors import WorkspaceError

_DROP_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")
IDENTITY = ["-c", "user.name=agentstack", "-c", "user.email=agentstack@localhost"]


def git(
    cwd: Path,
    *args: str,
    check: bool = True,
    timeout_s: float = 120.0,
    max_output_bytes: int | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `git <args>` in `cwd`; raise WorkspaceError on failure when `check` is set."""
    env = {k: v for k, v in os.environ.items() if k not in _DROP_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    deadline = time.monotonic() + timeout_s
    overrides = driver_overrides(cwd, env, max(deadline - time.monotonic(), 0.001))
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WorkspaceError("Git command deadline reached during configuration inspection")
    if args and args[0] == "diff":
        args = ("diff", "--no-ext-diff", "--no-textconv", *args[1:])
    try:
        if max_output_bytes is not None:
            raw = capture(["git", *SAFE, *overrides, *args], cwd, env, remaining, max_output_bytes)
            done = subprocess.CompletedProcess(
                raw.args,
                raw.returncode,
                raw.stdout.decode("utf-8", errors="surrogateescape"),
                raw.stderr.decode("utf-8", errors="surrogateescape"),
            )
        else:
            done = subprocess.run(  # noqa: S603 - fixed argv, no shell
                ["git", *SAFE, *overrides, *args],  # noqa: S607
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                errors="surrogateescape",
                check=False,
                timeout=remaining,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"git {args[0]} failed: {exc}") from exc
    if check and done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip())[:300]
        raise WorkspaceError(f"git {args[0]} failed: {detail}")
    return done
