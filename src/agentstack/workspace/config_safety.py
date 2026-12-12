"""Neutralize Git-configured programs without changing repository or global configuration."""

from pathlib import Path

from agentstack.workspace.bounded import capture
from agentstack.workspace.errors import WorkspaceError

SAFE = [
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "submodule.recurse=false",
]


def driver_overrides(cwd: Path, env: dict[str, str], timeout_s: float) -> list[str]:
    """Disable all configured filters/diff programs and reject external merge drivers."""
    pattern = (
        r"^(filter\..*\.(clean|smudge|process|required)|merge\..*\.driver|"
        r"diff\..*\.(command|textconv)|diff\.external)$"
    )
    try:
        result = capture(
            ["git", *SAFE, "config", "--null", "--name-only", "--get-regexp", pattern],
            cwd,
            env,
            timeout_s,
            1 << 20,
        )
    except (OSError, WorkspaceError) as exc:
        raise WorkspaceError("cannot inspect Git driver configuration safely") from exc
    if result.returncode not in (0, 1) or len(result.stdout) > 1 << 20:
        raise WorkspaceError("cannot inspect Git driver configuration safely")
    options: dict[str, str] = {}
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        name = raw.decode("utf-8", errors="strict")
        if name.startswith("merge."):
            raise WorkspaceError("configured external Git merge drivers are not permitted")
        if name.startswith("filter."):
            prefix = name.rsplit(".", 1)[0]
            for suffix in ("clean", "smudge", "process"):
                options[f"{prefix}.{suffix}"] = ""
            options[f"{prefix}.required"] = "false"
        else:
            options[name] = ""
    return [part for key, value in options.items() for part in ("-c", f"{key}={value}")]
