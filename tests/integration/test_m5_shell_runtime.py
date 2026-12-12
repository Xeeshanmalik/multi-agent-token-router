"""Real terminal facade lifecycle and source-only merge, using a fake provider."""

import io
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.console import Console
from test_m3_director_support import git, init_repo

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import TaskRecord, TaskStatus
from agentstack.director.runtime import Approval, Runtime, build_runtime
from agentstack.surfaces.service import RuntimeSurfaceService
from agentstack.surfaces.shell import run_shell
from agentstack.workspace.state import JsonTaskStore


def test_shell_confirmed_fake_write_and_merge_use_existing_runtime_seals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setattr(
        "agentstack.surfaces.service.load_config", lambda repo: Config(verify="test -f result.txt")
    )
    adapter = FakeAdapter(
        default=FakeOutcome(files={"result.txt": "ok"}), runs_dir=tmp_path / "runs"
    )

    def factory(
        root: Path, config: Config, approve: Approval, progress: Callable[[TaskRecord], None]
    ) -> Runtime:
        return build_runtime(
            root,
            config,
            approve,
            adapters={("local", 1): adapter},
            db_path=tmp_path / "db",
            progress=progress,
        )

    service = RuntimeSurfaceService(repo, runtime_factory=factory)
    commands = 0
    approvals = 0

    def read(prompt: str) -> str:
        nonlocal commands, approvals
        if prompt.startswith("Approve?"):
            approvals += 1
            return "yes"
        commands += 1
        if commands == 1:
            return "@local fix result.txt"
        if commands == 2:
            return "/merge " + JsonTaskStore(repo).list()[0].id
        return "/exit"

    output = io.StringIO()
    run_shell(service, read=read, console=Console(file=output, width=120, color_system=None))
    assert approvals == 2
    assert JsonTaskStore(repo).list()[0].status is TaskStatus.MERGED
    assert (repo / "result.txt").read_text() == "ok"
    assert git(repo, "ls-files", "--", ".agentstack") == ""
    assert "routed:" in output.getvalue()
    assert "running:" in output.getvalue()
    assert "completed:" in output.getvalue()
