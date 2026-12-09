"""macOS LaunchAgent for the model server: `~/Library/LaunchAgents/com.agentstack.model.plist`."""

import os
import plistlib
from pathlib import Path

from agentstack.daemon import DAEMON_LOG, DaemonStatus, Runner, run_command

LABEL = "com.agentstack.model"


def plist_path(home: Path | None = None) -> Path:
    """Return where the LaunchAgent plist lives."""
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render_plist(argv: list[str], env: dict[str, str], log_path: Path = DAEMON_LOG) -> bytes:
    """Render the plist: run `argv` at load, keep it alive, log to `log_path`."""
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": argv,
            "EnvironmentVariables": env,
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
    )


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(
    argv: list[str],
    env: dict[str, str],
    *,
    home: Path | None = None,
    run: Runner = run_command,
    log_path: Path = DAEMON_LOG,
) -> Path:
    """Write the plist and load it with `launchctl bootstrap`; returns the plist path."""
    path = plist_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_plist(argv, env, log_path))
    run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])  # reload cleanly if already loaded
    if run(["launchctl", "bootstrap", _domain(), str(path)]) != 0:
        raise RuntimeError(f"launchctl bootstrap failed for {path}")
    return path


def uninstall(*, home: Path | None = None, run: Runner = run_command) -> None:
    """Unload the LaunchAgent and delete its plist."""
    run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
    plist_path(home).unlink(missing_ok=True)


def stop(*, run: Runner = run_command) -> None:
    """Unload the service for now; the plist stays so a later login or `install` restarts it."""
    run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])


def status(*, home: Path | None = None, run: Runner = run_command) -> DaemonStatus:
    """Report whether the plist exists and `launchctl print` knows the service."""
    path = plist_path(home)
    loaded = run(["launchctl", "print", f"{_domain()}/{LABEL}"]) == 0
    return DaemonStatus(installed=path.is_file(), loaded=loaded, path=path)
