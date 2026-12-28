"""Real runtime golden execution uses fake adapters, pinned clones and honest receipts."""

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import (
    ClassifierOutput,
    GoldenCase,
    GoldenExecutionRequest,
    GoldenSet,
    RoutingDecision,
)
from agentstack.director import runtime as composition
from agentstack.director.policy import Router
from agentstack.eval.executor import LocalGoldenExecutor, validate_refs
from agentstack.eval.runner import GoldenRunner
from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore
from agentstack.workspace.git import git


def repository(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "commit.gpgsign", "false")
    (root / "a.py").write_text("def value(): return 1\n")
    git(root, "add", "a.py")
    git(root, "commit", "-qm", "base")
    base = git(root, "rev-parse", "HEAD").stdout.strip()
    (root / "a.py").write_text("def value(): return 2\n")
    git(root, "commit", "-qam", "current")
    return root, base


class ScriptedRouter(Router):
    """Retain real privacy guards while supplying a deterministic offline classifier route."""

    def route(self, task, context, options, eligible, history):  # type: ignore[no-untyped-def]
        return RoutingDecision(
            task_id=task.id,
            layer="classifier",
            agent="codex",
            tier=2,
            readonly=options.readonly,
            candidates=list(eligible),
            reasons=["offline fixture"],
            classifier=ClassifierOutput(
                task_type="bugfix",
                complexity=3,
                est_files_touched=1,
                needs_design=False,
                context_tokens=0,
                risk="low",
                multimodal=False,
                confidence=1.0,
                rationale="offline fixture",
            ),
        )


def suite(base: str, count: int = 1) -> GoldenSet:
    verify = f"{sys.executable} -c 'from a import value; assert value() == 3'"
    return GoldenSet(
        cases=tuple(
            GoldenCase(
                id=f"case-{n}",
                task="Fix the small bug in a.py.",
                repo_ref=base,
                verify=verify,
                cheapest_tier=2,
            )
            for n in range(count)
        ),
        manifest_digest=hashlib.sha256(b"offline manifest").hexdigest(),
    )


def test_ten_fake_cases_use_pinned_isolated_runtime_and_do_not_train(tmp_path: Path) -> None:
    source, base = repository(tmp_path)
    batch = suite(base, 10)
    validate_refs(source, batch)
    before = git(source, "status", "--porcelain").stdout
    head = git(source, "rev-parse", "HEAD").stdout
    worktrees = git(source, "worktree", "list", "--porcelain").stdout
    clones: list[Path] = []
    adapters: list[FakeAdapter] = []
    database = tmp_path / "telemetry.db"

    def factory(repo, config, approve, *, db_path=None, learn=True):  # type: ignore[no-untyped-def]
        assert learn is False
        assert (repo / "a.py").read_text() == "def value(): return 1\n"
        clones.append(repo)
        fake = FakeAdapter(
            name="codex",
            tier=2,
            runs_dir=repo / ".agentstack" / "runs",
            script=[FakeOutcome(files={"a.py": "def value(): return 3\n"})],
        )
        adapters.append(fake)
        runtime = composition.build_runtime(
            repo, config, approve, db_path=db_path, adapters={("codex", 2): fake}, learn=learn
        )
        runtime.director._router = ScriptedRouter(config, None)
        return runtime

    executor = LocalGoldenExecutor(
        source,
        Config(),
        batch,
        run_id="ten",
        paid_approved=True,
        approve_verify=lambda command: True,
        database=database,
        runtime_factory=factory,
        evidence="fake",
    )
    store = SqliteAdaptiveMetricsStore(database)
    report = GoldenRunner(repo_hash="a" * 64, evidence="fake").run(
        batch,
        run_id="ten",
        execute=executor,
        approve_verify=executor.approve_verify,
        record_run=store.record_run,
        record_case=store.record_case,
    )
    assert report.run.status == "completed"
    assert report.executed_count == report.passed_count == 10
    assert report.routing_accuracy == report.pass_rate == 1.0
    assert sum(len(fake.calls) for fake in adapters) == 10
    assert all(not clone.exists() for clone in clones)
    assert (source / "a.py").read_text() == "def value(): return 2\n"
    assert git(source, "status", "--porcelain").stdout == before
    assert git(source, "rev-parse", "HEAD").stdout == head
    assert git(source, "worktree", "list", "--porcelain").stdout == worktrees
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evaluation_cases").fetchone() == (10,)
        assert conn.execute("SELECT COUNT(*) FROM adaptive_outcomes").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM adaptive_decisions").fetchone() == (10,)


def test_executor_refuses_changed_or_unapproved_case_without_factory(tmp_path: Path) -> None:
    source, base = repository(tmp_path)
    batch = suite(base)

    def forbidden(*args, **kwargs):  # type: ignore[no-untyped-def]
        pytest.fail("unapproved case created runtime")

    executor = LocalGoldenExecutor(
        source,
        Config(),
        batch,
        run_id="run",
        paid_approved=True,
        approve_verify=lambda command: True,
        runtime_factory=forbidden,
    )
    request = GoldenExecutionRequest(run_id="run", case=batch.cases[0])
    with pytest.raises(PermissionError):
        executor.execute(request)
    assert executor.approve_verify(batch.cases[0].verify)
    changed = request.model_copy(
        update={"case": batch.cases[0].model_copy(update={"task": "changed"})}
    )
    with pytest.raises(PermissionError):
        executor.execute(changed)


def test_cancellation_closes_runtime_removes_clones_and_preserves_cost_liability(
    tmp_path: Path,
) -> None:
    source, base = repository(tmp_path)
    batch = suite(base, 2)
    clones: list[Path] = []
    database = tmp_path / "db"

    class Interrupt(FakeAdapter):
        def run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt

    def factory(repo, config, approve, *, db_path=None, learn=True):  # type: ignore[no-untyped-def]
        clones.append(repo)
        fake = Interrupt(name="codex", tier=2, runs_dir=repo / ".agentstack" / "runs")
        runtime = composition.build_runtime(
            repo, config, approve, db_path=db_path, adapters={("codex", 2): fake}, learn=learn
        )
        runtime.director._router = ScriptedRouter(config, None)
        return runtime

    executor = LocalGoldenExecutor(
        source,
        Config(),
        batch,
        run_id="cancel",
        paid_approved=True,
        approve_verify=lambda command: True,
        database=database,
        runtime_factory=factory,
        evidence="fake",
    )
    store = SqliteAdaptiveMetricsStore(database)
    with pytest.raises(KeyboardInterrupt):
        GoldenRunner(repo_hash="a" * 64, evidence="fake").run(
            batch,
            run_id="cancel",
            execute=executor,
            approve_verify=executor.approve_verify,
            record_run=store.record_run,
            record_case=store.record_case,
        )
    assert len(clones) == 1
    assert not clones[0].exists()
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT status FROM evaluation_runs").fetchone() == ("cancelled",)
        assert conn.execute("SELECT status FROM tasks").fetchone() == ("failed",)
        assert conn.execute("SELECT status FROM budget_reservations").fetchone() == ("unknown",)
    assert (source / "a.py").read_text() == "def value(): return 2\n"
