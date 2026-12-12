"""Fresh-clone open composition with actual init/shell/runtime and fake backend/adapters."""

import io
import json
from pathlib import Path

import pytest
from rich.console import Console
from test_m3_director_support import git, init_repo
from typer.testing import CliRunner

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.cli import app
from agentstack.commands import experience
from agentstack.director import runtime
from agentstack.surfaces.service import RuntimeSurfaceService
from agentstack.workspace.state import JsonTaskStore


def test_fresh_clone_open_initializes_then_runs_guarded_fake_shell_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentstack.surfaces.shell import run_shell

    repo = init_repo(tmp_path / "repo with spaces")
    before = git(repo, "rev-parse", "HEAD")
    adapter = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"}, summary="Done")], runs_dir=tmp_path / "runs"
    )
    order: list[str] = []
    output = io.StringIO()

    def backend_ready(**kwargs: object) -> None:
        assert Path.cwd() == repo
        assert kwargs["detach"] is True
        assert kwargs["yes"] is False
        assert (repo / "AGENTS.md").is_file()
        config = json.loads((repo / ".mcp.json").read_text())
        assert config["mcpServers"]["director"]["args"] == ["mcp"]
        order.append("backend")

    def fake_shell() -> None:
        order.append("shell")

        def factory(root, config, approve, progress):
            return runtime.build_runtime(
                root,
                config,
                approve,
                progress=progress,
                adapters={("local", 1): adapter},
                db_path=tmp_path / "db",
            )

        facade = RuntimeSurfaceService(repo, runtime_factory=factory)
        lines = iter(["@local fix result.txt", "yes", "/exit"])
        run_shell(
            facade, console=Console(file=output, force_terminal=False), read=lambda _: next(lines)
        )

    monkeypatch.setattr(experience.backend, "up", backend_ready)
    monkeypatch.setattr(experience, "shell_current", fake_shell)
    result = CliRunner().invoke(app, ["open", str(repo)], input="true\n")
    assert result.exit_code == 0, result.output
    assert order == ["backend", "shell"]
    record = JsonTaskStore(repo).list()[0]
    assert record.status.value == "passed"
    assert record.workspace is not None
    assert (record.workspace.path / "result.txt").read_text() == "ok"
    assert not (repo / "result.txt").exists()
    assert git(repo, "rev-parse", "HEAD") == before
    assert "routed:" in output.getvalue()
    assert "completed:" in output.getvalue()


def test_aborted_initialization_never_starts_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")

    def forbidden(**kwargs: object) -> None:
        pytest.fail("backend was activated after declined initialization")

    monkeypatch.setattr(experience.backend, "up", forbidden)
    result = CliRunner().invoke(app, ["open", str(repo)], input="\nn\n")
    assert result.exit_code != 0
    assert not (repo / "agentstack.yaml").exists()
    assert not (repo / ".agentstack").exists()
