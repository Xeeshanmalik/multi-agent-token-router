import re

import pytest
from typer.testing import CliRunner

from agentstack import __version__
from agentstack.cli import EXIT_NOT_IMPLEMENTED, app

runner = CliRunner()
ANSI = re.compile(r"\x1b\[[0-9;]*m")

COMMANDS = [
    "doctor", "init", "up", "down", "daemon", "open", "install-launchers",
    "shell", "run", "plan", "status", "merge", "discard", "stats", "eval", "mcp",
]  # fmt: skip


def test_help_lists_every_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.output


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


@pytest.mark.parametrize(
    "argv",
    [["shell"], ["stats", "--web"], ["plan", "an epic"]],
)
def test_unbuilt_command_exits_not_implemented(argv: list[str]) -> None:
    result = runner.invoke(app, argv)
    assert result.exit_code == EXIT_NOT_IMPLEMENTED


def test_run_accepts_agent_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentstack.commands import director

    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(director, "run_task", lambda text, agent, **kw: calls.append((text, agent)))
    result = runner.invoke(app, ["run", "fix it", "@codex", "--dry-run"])
    assert result.exit_code == 0
    assert calls == [("fix it", "codex")]


def test_run_rejects_unknown_agent_tag() -> None:
    result = runner.invoke(app, ["run", "fix it", "@gpt"])
    assert result.exit_code != 0
    assert result.exit_code != EXIT_NOT_IMPLEMENTED


def test_invalid_gpu_rejected() -> None:
    result = runner.invoke(app, ["up", "--gpu", "rocm"])
    assert result.exit_code != 0
    assert result.exit_code != EXIT_NOT_IMPLEMENTED


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["up", "--help"], "--profile"),
        (["doctor", "--help"], "--bench"),
        (["daemon", "--help"], "install"),
    ],
)
def test_backend_commands_are_mounted(argv: list[str], expected: str) -> None:
    result = runner.invoke(app, argv)
    assert result.exit_code == 0
    assert expected in ANSI.sub("", result.output)  # CI colours help text, splitting `--flag`
