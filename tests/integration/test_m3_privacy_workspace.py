"""Review regressions at the boundaries between routing and managed task workspaces."""

import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from test_m3_director_support import git, make_env

from agentstack.adapters._common import git_changed_files
from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.contracts import AgentResult, RoutingContext, TaskSpec, TaskStatus
from agentstack.director import orchestration_state
from agentstack.workspace.errors import WorkspaceError


def test_secret_created_in_worktree_blocks_cloud_escalation(tmp_path: Path) -> None:
    local = FakeAdapter(
        script=[
            FakeOutcome(
                kind="fail",
                files={"notes.txt": "api_key = 'synthetic-review-secret'\n"},
            )
        ],
        runs_dir=tmp_path / "runs",
    )
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is TaskStatus.FAILED
    assert len(local.calls) == 1
    assert cloud.calls == []
    assert not (env.repo / "notes.txt").exists()
    assert record.workspace is not None
    assert (record.workspace.path / "notes.txt").is_file()


def test_availability_wait_is_bounded_by_task_deadline(tmp_path: Path) -> None:
    class SlowProbe(FakeAdapter):
        def available(self) -> bool:
            time.sleep(0.2)
            return True

    slow = SlowProbe(runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): slow})
    started = time.monotonic()
    record = env.director.run(
        env.task("fix result.txt", timeout_s=0.03),
        RoutingContext(repo_root=env.repo),
        env.options(forced_agent="local"),
    )
    elapsed = time.monotonic() - started
    assert elapsed < 0.15
    assert record.status is TaskStatus.FAILED
    assert record.stop_reason is not None
    assert record.stop_reason.startswith("deadline_exceeded")
    assert slow.calls == []


def test_committed_worker_secret_is_scanned_against_task_base(tmp_path: Path) -> None:
    class CommittingWorker(FakeAdapter):
        def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
            result = super().run(task, cwd, readonly, resume)
            git(cwd, "add", "notes.txt")
            git(cwd, "commit", "-q", "-m", "worker commit")
            assert git_changed_files(cwd) == []
            return result.model_copy(update={"files_changed": []})

    local = CommittingWorker(
        script=[
            FakeOutcome(
                kind="fail",
                files={"notes.txt": "api_key = 'synthetic-review-secret'\n"},
            )
        ],
        runs_dir=tmp_path / "runs",
    )
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is TaskStatus.FAILED
    assert record.attempts[0].result.files_changed == []
    assert cloud.calls == []
    assert not (env.repo / "notes.txt").exists()


def test_failed_workspace_inspection_stops_before_cloud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = FakeAdapter(script=[FakeOutcome(kind="fail")], runs_dir=tmp_path / "runs")
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    original = orchestration_state.git

    def inspect(cwd: Path, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "diff":
            raise WorkspaceError("workspace privacy inspection unavailable")
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(orchestration_state, "git", inspect)
    with pytest.raises(WorkspaceError, match="privacy inspection unavailable"):
        env.run("fix result.txt", forced_agent="local")
    assert cloud.calls == []
    assert env.store.get("t1").status is TaskStatus.FAILED


def test_deleted_changed_file_cannot_hide_prior_secret_from_cloud(tmp_path: Path) -> None:
    class DeletingWorker(FakeAdapter):
        def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
            (cwd / "old.txt").unlink()
            return super().run(task, cwd, readonly, resume)

    local = DeletingWorker(script=[FakeOutcome(kind="fail")], runs_dir=tmp_path / "runs")
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    (env.repo / "old.txt").write_text("api_key = 'synthetic-review-secret'\n")
    git(env.repo, "add", "old.txt")
    git(env.repo, "commit", "-q", "-m", "baseline")
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is TaskStatus.FAILED
    assert cloud.calls == []


def test_overwritten_secret_in_removed_diff_side_blocks_cloud(tmp_path: Path) -> None:
    local = FakeAdapter(
        script=[
            FakeOutcome(
                kind="fail",
                files={"old.txt": "safe replacement\n"},
            )
        ],
        runs_dir=tmp_path / "runs",
    )
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    (env.repo / "old.txt").write_text("api_key = 'synthetic-review-secret'\n")
    git(env.repo, "add", "old.txt")
    git(env.repo, "commit", "-q", "-m", "baseline")
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is TaskStatus.FAILED
    assert cloud.calls == []
    assert record.workspace is not None
    assert (record.workspace.path / "old.txt").read_text() == "safe replacement\n"


@pytest.mark.parametrize(
    "where", ["blob", "reused_blob", "filename_secret", "message", "private_path", "public"]
)
def test_task_history_cannot_hide_net_zero_private_changes(tmp_path: Path, where: str) -> None:
    class HistoryWorker(FakeAdapter):
        def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
            result = super().run(task, cwd, readonly, resume)
            if where == "message":
                git(
                    cwd,
                    "commit",
                    "--allow-empty",
                    "-q",
                    "-m",
                    "api_key = 'synthetic-review-secret'",
                )
            else:
                name = "secret.env" if where == "private_path" else "temporary.txt"
                if where == "filename_secret":
                    name = "public/" + "sk-" + "s" * 24 + ".txt"
                file = cwd / name
                file.parent.mkdir(parents=True, exist_ok=True)
                content = (
                    "api_key = 'synthetic-review-secret'"
                    if where in ("blob", "reused_blob")
                    else "safe"
                )
                file.write_text(content)
                git(cwd, "add", name)
                git(cwd, "commit", "-q", "-m", "intermediate")
                file.unlink()
                git(cwd, "add", name)
                git(cwd, "commit", "-q", "-m", "cleanup")
            assert git_changed_files(cwd) == []
            return result.model_copy(update={"files_changed": []})

    local = HistoryWorker(script=[FakeOutcome(kind="fail")], runs_dir=tmp_path / "runs")
    cloud = FakeAdapter(
        name="codex",
        tier=2,
        script=[FakeOutcome(files={"result.txt": "ok\n"})],
        runs_dir=tmp_path / "runs",
    )
    env = make_env(tmp_path, {("local", 1): local, ("codex", 2): cloud})
    if where == "reused_blob":
        (env.repo / "baseline-data.txt").write_text("api_key = 'synthetic-review-secret'")
        git(env.repo, "add", "baseline-data.txt")
        git(env.repo, "commit", "-q", "-m", "baseline")
    elif where == "filename_secret":
        original = env.repo / "original" / ("sk-" + "s" * 24 + ".txt")
        original.parent.mkdir()
        original.write_text("safe")
        git(env.repo, "add", "original")
        git(env.repo, "commit", "-q", "-m", "baseline")
    record = env.run("fix result.txt", forced_agent="local")
    assert record.status is (TaskStatus.PASSED if where == "public" else TaskStatus.FAILED)
    assert len(cloud.calls) == (1 if where == "public" else 0)
