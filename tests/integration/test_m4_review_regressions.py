"""Adversarial integration regressions from independent M4 review, all offline."""

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from test_m3_director_support import git, init_repo

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.context.measurement import TokenComparator
from agentstack.context.services import ByteTokenCounter
from agentstack.contracts import (
    AgentResult,
    ContextRunOptions,
    RenderedBrief,
    RoutingContext,
    RunOptions,
    TaskSpec,
    TaskStatus,
    WorkspaceHandle,
)
from agentstack.director.context_artifacts import deliver
from agentstack.director.runtime import build_runtime
from agentstack.director.runtime_local import LocalAnswer, LocalServices
from agentstack.llm.local_client import FifoGate, LocalClient
from agentstack.telemetry.context_measurements import SqliteContextMeasurementStore
from agentstack.workspace.errors import WorkspaceError
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager


def test_directory_swap_cannot_escape_brief_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    briefs = root / ".agentstack/briefs"
    briefs.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    real_open = os.open
    swapped = False

    def race(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if str(path).startswith(".delivery-") and not swapped:
            swapped = True
            briefs.rename(briefs.with_name("old-briefs"))
            briefs.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", race)
    text = "brief"
    rendered = RenderedBrief(
        text=text,
        content_sha256=hashlib.sha256(text.encode()).hexdigest(),
        tokens=ByteTokenCounter().count(text),
    )
    with pytest.raises(RuntimeError, match="directory changed"):
        deliver(root, "task", rendered)
    assert list(outside.iterdir()) == []


def test_deleted_artifact_commit_cannot_enter_source_history(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    before = git(repo, "rev-parse", "HEAD")
    worker = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"})], runs_dir=tmp_path / "runs"
    )
    original = worker.run

    def commit_artifact(
        task: TaskSpec, cwd: Path, readonly: bool, resume: str | None
    ) -> AgentResult:
        result = original(task, cwd, readonly, resume)
        private = cwd / ".agentstack/private.md"
        private.write_text("private artifact")
        git(cwd, "add", "-f", ".agentstack/private.md")
        git(cwd, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "artifact")
        git(cwd, "rm", ".agentstack/private.md")
        git(cwd, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "delete")
        return result

    worker.run = commit_artifact  # type: ignore[method-assign]
    runtime = build_runtime(
        repo,
        Config(verify="true"),
        lambda a, c: True,
        adapters={("local", 1): worker},
        db_path=tmp_path / "db",
    )
    try:
        record = runtime.director.run(
            TaskSpec(id="history", text="fix result.txt"),
            RoutingContext(repo_root=repo),
            RunOptions(forced_agent="local", approved_verify="true"),
        )
        assert record.status is TaskStatus.PASSED
        assert record.workspace is not None
        with pytest.raises(WorkspaceError, match="history contains managed artifacts"):
            WorktreeManager(JsonTaskStore(repo)).merge(record.workspace)
        assert git(repo, "rev-parse", "HEAD") == before
        assert git(repo, "log", "--format=", "--name-only", "--", ".agentstack") == ""
    finally:
        runtime.close()


def test_different_execution_semantics_are_incomparable(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    db = tmp_path / "db"
    for mode, readonly in (("baseline", True), ("brief", False)):
        adapter = FakeAdapter(runs_dir=tmp_path / "runs")
        runtime = build_runtime(
            repo,
            Config(verify="true"),
            lambda a, c: True,
            adapters={("local", 1): adapter},
            db_path=db,
        )
        try:
            record = runtime.director.run(
                TaskSpec(id=mode, text="fix README.md"),
                RoutingContext(repo_root=repo),
                RunOptions(
                    forced_agent="local",
                    readonly=readonly,
                    approved_verify=None if readonly else "true",
                ),
                context_options=ContextRunOptions(
                    mode=mode, experiment_id="scope", sample_id="one"
                ),
            )
            assert record.status is TaskStatus.PASSED
        finally:
            runtime.close()
    records = SqliteContextMeasurementStore(db).list(since=datetime.now(UTC) - timedelta(days=1))
    report = TokenComparator().compare(records)[0]
    assert report.pairs[0].status == "provenance_mismatch"
    assert report.saved_tokens is None


def test_local_missing_usage_yields_unknown_comparison(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    db = tmp_path / "db"

    def respond(request: httpx.Request) -> httpx.Response:
        result = {"status": "done", "summary": "answer", "files_changed": [], "followups": []}
        chunk = {"choices": [{"delta": {"content": json.dumps(result)}}]}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

    for mode in ("baseline", "brief"):
        gate = FifoGate(1)
        client = LocalClient(
            "http://fake/v1",
            "fake-model",
            lambda effort: {},
            gate=gate,
            transport=httpx.MockTransport(respond),
        )
        services = LocalServices(client, gate, lambda: True, "http://fake/v1")
        adapter = LocalAnswer(services, Config(), tmp_path / "runs")
        runtime = build_runtime(
            repo,
            Config(),
            lambda a, c: True,
            adapters={("local", 0): adapter},
            identities={("local", 0): ("fake-model", "fake-v1")},
            db_path=db,
        )
        try:
            record = runtime.director.run(
                TaskSpec(id=mode, text="What is a closure?"),
                RoutingContext(repo_root=repo),
                RunOptions(readonly=True),
                context_options=ContextRunOptions(
                    mode=mode, experiment_id="unknown", sample_id="one", evidence="fake"
                ),
            )
            assert record.status is TaskStatus.PASSED
        finally:
            runtime.close()
            client.close()
    records = SqliteContextMeasurementStore(db).list(since=datetime.now(UTC) - timedelta(days=1))
    report = TokenComparator().compare(records)[0]
    assert report.pairs[0].status == "unknown_usage"
    assert report.saved_tokens is None


def test_cancelled_fake_call_keeps_unknown_usage_and_fake_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")

    def interrupt(*args: object, **kwargs: object) -> AgentResult:
        raise KeyboardInterrupt

    monkeypatch.setattr(adapter, "run", interrupt)
    db = tmp_path / "db"
    runtime = build_runtime(
        repo, Config(), lambda a, c: True, adapters={("local", 1): adapter}, db_path=db
    )
    try:
        with pytest.raises(KeyboardInterrupt):
            runtime.director.run(
                TaskSpec(id="cancel", text="review README.md"),
                RoutingContext(repo_root=repo),
                RunOptions(readonly=True, forced_agent="local"),
                context_options=ContextRunOptions(evidence="live"),
            )
    finally:
        runtime.close()
    record = SqliteContextMeasurementStore(db).list(since=datetime.now(UTC) - timedelta(days=1))[0]
    assert record.evidence == "fake"
    assert record.completed is False
    assert record.provider_usage.method == "unknown"
    assert len(record.execution) == 1


def test_terminal_failure_is_adopted_into_the_last_brief(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    adapter = FakeAdapter(
        script=[FakeOutcome(kind="fail", summary="compiler failed: missing widget")],
        runs_dir=tmp_path / "runs",
    )
    runtime = build_runtime(
        repo, Config(), lambda a, c: True, adapters={("local", 1): adapter}, db_path=tmp_path / "db"
    )
    try:
        record = runtime.director.run(
            TaskSpec(id="failure", text="fix README.md"),
            RoutingContext(repo_root=repo),
            RunOptions(forced_agent="local", readonly=True),
        )
        assert record.status is TaskStatus.FAILED
        assert record.context is not None
        assert record.context.brief is not None
        text = record.context.brief.path.read_text()
        assert "compiler failed: missing widget" in text
        assert "## Last failure" in text
    finally:
        runtime.close()


def test_worker_commit_does_not_change_measurement_starting_base(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    starting = git(repo, "rev-parse", "HEAD").strip()
    db = tmp_path / "db"
    for mode in ("baseline", "brief"):
        worker = FakeAdapter(
            script=[FakeOutcome(files={"result.txt": "ok"})], runs_dir=tmp_path / "runs"
        )
        review = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
        original = worker.run

        def commit_source(
            task: TaskSpec,
            cwd: Path,
            readonly: bool,
            resume: str | None,
            call: Callable[[TaskSpec, Path, bool, str | None], AgentResult] = original,
        ) -> AgentResult:
            result = call(task, cwd, readonly, resume)
            git(cwd, "add", "result.txt")
            git(
                cwd,
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.com",
                "commit",
                "-qm",
                "result",
            )
            return result

        worker.run = commit_source  # type: ignore[method-assign]
        runtime = build_runtime(
            repo,
            Config(verify="true"),
            lambda a, c: True,
            adapters={("local", 1): worker, ("codex", 2): review},
            db_path=db,
        )
        try:
            record = runtime.director.run(
                TaskSpec(id=mode, text="fix authentication in result.txt"),
                RoutingContext(repo_root=repo),
                RunOptions(
                    forced_agent="local", approved_verify="true", approved_cloud_caps={"codex": 0.1}
                ),
                context_options=ContextRunOptions(
                    mode=mode, experiment_id="committed", sample_id="one"
                ),
            )
            assert record.status is TaskStatus.PASSED
            assert record.review_passed is True
        finally:
            runtime.close()
    observations = SqliteContextMeasurementStore(db).list(
        since=datetime.now(UTC) - timedelta(days=1)
    )
    assert {row.base_commit for row in observations} == {starting}
    assert TokenComparator().compare(observations)[0].complete is True


def test_source_advance_before_workspace_creation_uses_actual_workspace_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    db = tmp_path / "db"
    for mode in ("baseline", "brief"):
        adapter = FakeAdapter(runs_dir=tmp_path / "runs")
        runtime = build_runtime(
            repo, Config(), lambda a, c: True, adapters={("local", 1): adapter}, db_path=db
        )
        original = runtime.director._workspaces.prepare
        if mode == "brief":

            def advance(
                root: Path,
                task_id: str,
                readonly: bool,
                prepare: Callable[[Path, str, bool], WorkspaceHandle] = original,
            ) -> WorkspaceHandle:
                (root / "README.md").write_text("new starting source")
                git(root, "add", "README.md")
                git(root, "commit", "-qm", "advance")
                return prepare(root, task_id, readonly)

            monkeypatch.setattr(runtime.director._workspaces, "prepare", advance)
        try:
            record = runtime.director.run(
                TaskSpec(id=mode, text="review README.md"),
                RoutingContext(repo_root=repo),
                RunOptions(readonly=True, forced_agent="local"),
                context_options=ContextRunOptions(
                    mode=mode, experiment_id="moving", sample_id="one"
                ),
            )
            assert record.status is TaskStatus.PASSED
            assert record.workspace is not None
        finally:
            runtime.close()
    observations = SqliteContextMeasurementStore(db).list(
        since=datetime.now(UTC) - timedelta(days=1)
    )
    assert len({row.base_commit for row in observations}) == 2
    report = TokenComparator().compare(observations)[0]
    assert report.pairs[0].status == "provenance_mismatch"
    assert report.saved_tokens is None
