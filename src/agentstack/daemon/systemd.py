"""Linux `systemd --user` unit for the model server: `~/.config/systemd/user/`."""

from pathlib import Path

from agentstack.daemon import DAEMON_LOG, DaemonStatus, Runner, run_command

UNIT_NAME = "agentstack-model.service"


def unit_path(home: Path | None = None) -> Path:
    """Return where the user unit lives."""
    return (home or Path.home()) / ".config" / "systemd" / "user" / UNIT_NAME


def _quote(arg: str) -> str:
    """Quote one ExecStart word: systemd expands `%` and `$`, so double them."""
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def render_unit(argv: list[str], env: dict[str, str], log_path: Path = DAEMON_LOG) -> str:
    """Render the unit file: run `argv`, restart on failure, append output to `log_path`."""
    env_lines = "".join(f"Environment={_quote(f'{k}={v}')}\n" for k, v in sorted(env.items()))
    return (
        "[Unit]\n"
        "Description=agentstack local model server (127.0.0.1:8000)\n"
        "After=network.target\n\n"
        "[Service]\n"
        f"ExecStart={' '.join(_quote(a) for a in argv)}\n"
        f"{env_lines}"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        f"StandardOutput=append:{log_path}\n"
        f"StandardError=append:{log_path}\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def install(
    argv: list[str],
    env: dict[str, str],
    *,
    home: Path | None = None,
    run: Runner = run_command,
    log_path: Path = DAEMON_LOG,
) -> Path:
    """Write the unit, reload systemd and enable it now; returns the unit path."""
    path = unit_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_unit(argv, env, log_path), encoding="utf-8")
    if run(["systemctl", "--user", "daemon-reload"]) != 0:
        raise RuntimeError("systemctl --user daemon-reload failed")
    if run(["systemctl", "--user", "enable", "--now", UNIT_NAME]) != 0:
        raise RuntimeError(f"systemctl --user enable --now {UNIT_NAME} failed")
    return path


def uninstall(*, home: Path | None = None, run: Runner = run_command) -> None:
    """Disable and stop the unit, delete it and reload systemd."""
    run(["systemctl", "--user", "disable", "--now", UNIT_NAME])
    unit_path(home).unlink(missing_ok=True)
    run(["systemctl", "--user", "daemon-reload"])


def stop(*, run: Runner = run_command) -> None:
    """Stop the unit now; it stays enabled for the next login."""
    run(["systemctl", "--user", "stop", UNIT_NAME])


def status(*, home: Path | None = None, run: Runner = run_command) -> DaemonStatus:
    """Report whether the unit exists and is active."""
    path = unit_path(home)
    loaded = run(["systemctl", "--user", "is-active", "--quiet", UNIT_NAME]) == 0
    return DaemonStatus(installed=path.is_file(), loaded=loaded, path=path)
