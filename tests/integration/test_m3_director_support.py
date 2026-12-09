"""Real-component wiring for the Director integration tests (no test cases here).

Only the adapters are fake (`FakeAdapter`, or a local fake OpenAI server for the classifier).
Everything else is the real B1/B2 implementation over a temporary git repository and database.
"""

import sqlite3
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import AgentName, RunOptions, TaskRecord, TaskSpec
from agentstack.director.budget import BudgetGuard
from agentstack.director.orchestrator import Director
from agentstack.director.policy import Router
from agentstack.director.verify import CommandVerifier
from agentstack.llm.local_client import LocalClient
from agentstack.telemetry.db import SqliteTelemetryStore
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager

CAPS: dict[AgentName, float] = {"codex": 0.5, "google": 0.5, "claude": 0.5}
VERIFY = "grep -q ok result.txt"


def git(path: Path, *args: str) -> str:
    """Run git in `path` and return stdout."""
    done = subprocess.run(  # noqa: S603 - fixed argv in tests
        ["git", "-C", str(path), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def init_repo(path: Path) -> Path:
    """A git repository with one commit and `.agentstack/` ignored."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "T")
    git(path, "config", "commit.gpgsign", "false")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    (path / ".gitignore").write_text(".agentstack/\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path.resolve()


def writes() -> FakeOutcome:
    """An outcome whose worker writes the file the verify command looks for."""
    return FakeOutcome(files={"result.txt": "ok\n"}, summary="wrote result.txt")


def fake(tmp: Path, agent: AgentName, tier: int, *outcomes: FakeOutcome) -> FakeAdapter:
    """A scripted fake adapter."""
    return FakeAdapter(name=agent, tier=tier, script=list(outcomes), runs_dir=tmp / "runs")


class Skew:
    """A monotonic and wall clock that tests can push forward."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.offset)


@dataclass
class Env:
    """A Director over real stores, plus handles for assertions."""

    director: Director
    repo: Path
    db: Path
    store: JsonTaskStore
    workspaces: WorktreeManager
    budget: BudgetGuard
    telemetry: SqliteTelemetryStore
    clock: Skew
    adapters: Mapping[tuple[AgentName, int], FakeAdapter]
    summaries: list[tuple[str, int, float | None]]
    confirmations: list[tuple[AgentName, float]]

    def task(self, text: str, task_id: str = "t1", **kwargs: Any) -> TaskSpec:
        return TaskSpec(id=task_id, text=text, **kwargs)

    def options(self, **kwargs: Any) -> RunOptions:
        base: dict[str, Any] = {"approved_verify": VERIFY, "approved_cloud_caps": CAPS}
        return RunOptions.model_validate({**base, **kwargs})

    def run(self, text: str, task_id: str = "t1", **opts: Any) -> TaskRecord:
        from agentstack.contracts import RoutingContext

        context = RoutingContext(repo_root=self.repo)
        return self.director.run(self.task(text, task_id), context, self.options(**opts))

    def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


def make_env(
    tmp: Path,
    adapters: Mapping[tuple[AgentName, int], FakeAdapter],
    *,
    config: Config | None = None,
    client: LocalClient | None = None,
    confirm: bool = True,
) -> Env:
    """Wire real components over a fresh repository and database."""
    repo = init_repo(tmp / "repo")
    cfg = config or Config()
    clock = Skew()
    db = tmp / "telemetry.db"
    store = JsonTaskStore(repo)
    confirmations: list[tuple[AgentName, float]] = []
    summaries: list[tuple[str, int, float | None]] = []

    def confirm_paid(agent: AgentName, estimate: float) -> bool:
        confirmations.append((agent, estimate))
        return confirm

    def summarize(text: str, max_tokens: int, deadline: float | None) -> str:
        summaries.append((text, max_tokens, deadline))
        return "result.txt is missing or does not say ok"

    telemetry = SqliteTelemetryStore(db)
    budget = BudgetGuard(db, cfg.budgets, now=clock.now)
    workspaces = WorktreeManager(store)
    director = Director(
        config=cfg,
        router=Router(cfg, client),
        budget=budget,
        workspaces=workspaces,
        tasks=store,
        verifier=CommandVerifier(tmp / "verify-runs"),
        telemetry=telemetry,
        adapters=adapters,
        confirm_paid=confirm_paid,
        summarize=summarize,
        monotonic=clock.monotonic,
        now=clock.now,
    )
    return Env(
        director=director,
        repo=repo,
        db=db,
        store=store,
        workspaces=workspaces,
        budget=budget,
        telemetry=telemetry,
        clock=clock,
        adapters=adapters,
        summaries=summaries,
        confirmations=confirmations,
    )
