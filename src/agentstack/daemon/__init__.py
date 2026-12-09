"""Always-on model daemon: launchd on macOS, `systemd --user` on Linux (§5.1)."""

import subprocess
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

Runner = Callable[[list[str]], int]
DAEMON_LOG = Path.home() / ".agentstack" / "logs" / "backend.log"


class DaemonStatus(BaseModel):
    """Whether the daemon definition exists and whether the service manager has it loaded."""

    installed: bool
    loaded: bool
    path: Path


def run_command(argv: list[str]) -> int:
    """Run `argv` without a shell and return its exit code (127 if it cannot start)."""
    try:
        return subprocess.run(argv, capture_output=True, check=False).returncode  # noqa: S603
    except OSError:
        return 127
