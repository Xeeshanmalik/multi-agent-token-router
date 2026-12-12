"""Combined M4 map/selection/brief/state/measurement lifecycle, fake adapters only."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_m3_director_support import git, init_repo

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.context.measurement import TokenComparator
from agentstack.contracts import (
    AgentName,
    ContextRunOptions,
    RoutingContext,
    RunOptions,
    TaskSpec,
    TaskStatus,
)
from agentstack.director.runtime import build_runtime
from agentstack.telemetry.context_measurements import SqliteContextMeasurementStore
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager


def test_brief_is_delivered_and_merge_commits_only_source(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    # No ignore rule: artifact exclusion must not depend on .gitignore.
    (repo / ".gitignore").write_text("")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "unignored")
    adapter = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"})], runs_dir=tmp_path / "runs"
    )
    runtime = build_runtime(
        repo,
        Config(verify="test -f result.txt"),
        lambda a, c: True,
        adapters={("local", 1): adapter},
        db_path=tmp_path / "db",
    )
    try:
        record = runtime.director.run(
            TaskSpec(id="brief", text="fix result.txt"),
            RoutingContext(repo_root=repo),
            RunOptions(approved_verify="test -f result.txt"),
        )
        assert record.status is TaskStatus.PASSED
        assert record.context is not None
        assert record.context.brief is not None
        assert record.workspace is not None
        delivery = record.workspace.path / ".agentstack/briefs/brief.md"
        assert "## Relevant files" in delivery.read_text()
        assert record.context.brief.path.is_file()
        assert not (repo / "result.txt").exists()
        WorktreeManager(JsonTaskStore(repo)).merge(record.workspace)
        assert (repo / "result.txt").read_text() == "ok"
        assert git(repo, "ls-files", "--", ".agentstack") == ""
    finally:
        runtime.close()


def test_same_scope_session_resumes_with_newer_brief(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    first = FakeAdapter(
        name="codex",
        tier=2,
        script=[FakeOutcome(kind="fail", summary="need another attempt", session_id="session")],
        runs_dir=tmp_path / "runs",
    )
    second = FakeAdapter(name="codex", tier=3, runs_dir=tmp_path / "runs")
    runtime = build_runtime(
        repo,
        Config(),
        lambda a, c: True,
        adapters={("codex", 2): first, ("codex", 3): second},
        db_path=tmp_path / "db",
    )
    try:
        record = runtime.director.run(
            TaskSpec(id="resume", text="review README.md"),
            RoutingContext(repo_root=repo),
            RunOptions(forced_agent="codex", readonly=True, approved_cloud_caps={"codex": 0.1}),
        )
        assert record.status is TaskStatus.PASSED
        assert second.calls[0].resume == "session"
        assert record.context is not None
        assert record.context.brief is not None
        assert record.context.brief.revision >= 2
    finally:
        runtime.close()


def test_secret_in_raw_result_blocks_cloud_even_after_briefing(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    token = "sk-" + "a" * 24
    first = FakeAdapter(
        script=[FakeOutcome(kind="fail", summary=token)], runs_dir=tmp_path / "runs"
    )
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    runtime = build_runtime(
        repo,
        Config(),
        lambda a, c: True,
        adapters={("local", 1): first, ("codex", 2): cloud},
        db_path=tmp_path / "db",
    )
    try:
        record = runtime.director.run(
            TaskSpec(id="secret", text="review README.md"),
            RoutingContext(repo_root=repo),
            RunOptions(readonly=True, forced_agent="local", approved_cloud_caps={"codex": 0.1}),
        )
        assert record.status is TaskStatus.FAILED
        assert cloud.calls == []
        assert record.context is not None
        assert record.context.privacy_locked is True
    finally:
        runtime.close()


def test_five_fake_pairs_record_real_lifecycle_counts_and_stay_fake(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    db = tmp_path / "db"
    for sample in range(5):
        for mode in ("baseline", "brief"):
            outcome = FakeOutcome(tokens_in=100 if mode == "baseline" else 70, tokens_out=20)
            adapter = FakeAdapter(default=outcome, runs_dir=tmp_path / "runs")
            runtime = build_runtime(
                repo, Config(), lambda a, c: True, adapters={("local", 1): adapter}, db_path=db
            )
            try:
                record = runtime.director.run(
                    TaskSpec(id=f"{sample}-{mode}", text=f"review README.md sample {sample}"),
                    RoutingContext(repo_root=repo),
                    RunOptions(readonly=True),
                    context_options=ContextRunOptions(
                        mode=mode,
                        experiment_id="five",
                        sample_id=str(sample),
                        evidence="unverified",
                    ),
                )
                assert record.status is TaskStatus.PASSED
            finally:
                runtime.close()
    records = SqliteContextMeasurementStore(db).list(since=datetime.now(UTC) - timedelta(days=1))
    report = TokenComparator().compare(records)[0]
    assert report.evidence == "fake"
    assert len(report.pairs) == 5
    assert report.complete is True
    assert report.baseline_tokens == 600
    assert report.brief_tokens == 450
    assert report.saved_tokens == 150


@pytest.mark.parametrize("role", ["worker", "review"])
def test_mutated_brief_cannot_pass(tmp_path: Path, role: str) -> None:
    repo = init_repo(tmp_path / "repo")
    worker = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"})], runs_dir=tmp_path / "runs"
    )
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    target = worker if role == "worker" else cloud
    original = target.run

    def mutate(task: TaskSpec, cwd: Path, readonly: bool, resume: str | None):
        result = original(task, cwd, readonly, resume)
        assert task.brief_path is not None
        task.brief_path.write_text("mutated")
        return result

    target.run = mutate  # type: ignore[method-assign]
    adapters: dict[tuple[AgentName, int], FakeAdapter] = {("local", 1): worker}
    if role == "review":
        adapters[("codex", 2)] = cloud
    runtime = build_runtime(
        repo,
        Config(verify="test -f result.txt"),
        lambda a, c: True,
        adapters=adapters,
        db_path=tmp_path / "db",
    )
    try:
        with pytest.raises(RuntimeError, match="brief delivery was modified"):
            runtime.director.run(
                TaskSpec(id="mutation", text="fix authentication in result.txt"),
                RoutingContext(repo_root=repo),
                RunOptions(
                    approved_verify="test -f result.txt", approved_cloud_caps={"codex": 0.1}
                ),
            )
        assert JsonTaskStore(repo).get("mutation").status is TaskStatus.FAILED
    finally:
        runtime.close()
