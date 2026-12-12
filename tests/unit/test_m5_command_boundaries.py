"""M5 public command wiring preserves flags and defers side effects to guarded handlers."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from agentstack.cli import app
from agentstack.commands import backend, experience, stats
from agentstack.director import runtime


@pytest.mark.parametrize(
    ("argv", "handler"),
    [
        (["init", "folder with spaces"], "initialize_command"),
        (["open", "folder with spaces"], "open_project"),
    ],
)
def test_project_commands_forward_exact_paths(
    argv: list[str], handler: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []
    monkeypatch.setattr(experience, handler, lambda path: seen.append(path))
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0
    assert seen == [Path("folder with spaces")]


def test_stats_web_retains_since_without_starting_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, Path]] = []
    monkeypatch.setattr(stats, "serve", lambda since, path: seen.append((since, path)))
    monkeypatch.setattr(runtime, "GLOBAL_DIR", tmp_path)
    result = CliRunner().invoke(app, ["stats", "--web", "--since", "24h"])
    assert result.exit_code == 0
    assert seen == [("24h", tmp_path / "telemetry.db")]


def test_up_opens_shell_only_after_backend_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    plan = SimpleNamespace(profile_name="fake", profile=SimpleNamespace(benchmark_first=False))
    guard = SimpleNamespace(ok=True, message="fits")
    monkeypatch.setattr(backend, "_resolve", lambda *_args: (None, None, plan, guard))
    monkeypatch.setattr(backend, "build_backend", lambda *_args: object())
    monkeypatch.setattr(backend, "ensure_up", lambda *_args, **_kw: order.append("backend"))
    monkeypatch.setattr(experience, "shell_current", lambda: order.append("shell"))
    backend.up(gpu=None, engine=None, profile=None, detach=False, yes=False)
    assert order == ["backend", "shell"]


def test_up_detach_keeps_shell_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = SimpleNamespace(profile_name="fake", profile=SimpleNamespace(benchmark_first=False))
    guard = SimpleNamespace(ok=True, message="fits")
    monkeypatch.setattr(backend, "_resolve", lambda *_args: (None, None, plan, guard))
    monkeypatch.setattr(backend, "build_backend", lambda *_args: object())
    monkeypatch.setattr(backend, "ensure_up", lambda *_args, **_kw: None)

    def forbidden() -> None:
        pytest.fail("detached up opened shell")

    monkeypatch.setattr(experience, "shell_current", forbidden)
    backend.up(gpu=None, engine=None, profile=None, detach=True, yes=False)
