"""Review regressions at the boundaries between routing and managed task workspaces."""

import time
from pathlib import Path

from test_m3_director_support import make_env

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.contracts import RoutingContext, TaskStatus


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
