"""Coordinator-owned composition for M3; constructors never start model servers."""

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from agentstack.adapters._common import redact
from agentstack.adapters.claude_code import ClaudeCodeAdapter
from agentstack.adapters.codex import CodexAdapter
from agentstack.adapters.fake import FakeAdapter
from agentstack.adapters.google import GoogleAdapter
from agentstack.config import GLOBAL_DIR, Config
from agentstack.context.briefs import BriefBuilder
from agentstack.context.repomap import RepositoryMapBuilder
from agentstack.context.select import ContextSelector
from agentstack.context.services import ByteTokenCounter, LocalText
from agentstack.context.state import ContextSessions
from agentstack.contracts import (
    Adapter,
    AgentName,
    ContextRunOptions,
    EvidenceKind,
    RoutingDecision,
    RunOptions,
    TaskRecord,
)
from agentstack.director.budget import BudgetGuard
from agentstack.director.context_flow import TaskContextFlow
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestrator import Director
from agentstack.director.policy import Router
from agentstack.director.runtime_local import (
    LocalAnswer,
    LocalServices,
    LocalWorker,
    local_services,
)
from agentstack.director.verify import CommandVerifier
from agentstack.telemetry.context_measurements import SqliteContextMeasurementStore
from agentstack.telemetry.db import SqliteTelemetryStore
from agentstack.workspace.state import JsonTaskStore, managed_dir
from agentstack.workspace.worktrees import WorktreeManager

Approval = Callable[[str, str], bool]


@dataclass
class Runtime:
    """An explicitly closed runtime with per-task authorization, never implicit paid consent."""

    director: Director
    config: Config
    approve: Approval
    local: LocalServices | None
    evidence: EvidenceKind = "unverified"
    _approved: dict[AgentName, float] = field(default_factory=dict)

    def close(self) -> None:
        """Close the owned local HTTP client on success, failure or cancellation."""
        if self.local is not None:
            self.local.client.close()

    def preview_options(
        self, *, agent: AgentName | None, readonly: bool, max_usd: float | None
    ) -> RunOptions:
        """Quote conservative per-call reservations for planning; this grants no paid consent."""
        cap = (
            min(self.config.budgets.per_task_usd_max, max_usd)
            if max_usd is not None
            else (self.config.budgets.per_task_usd_max)
        )
        caps: dict[AgentName, float] = {a: cap for a in ("codex", "google", "claude")}
        return RunOptions(
            forced_agent=agent,
            readonly=readonly,
            dry_run=True,
            max_usd=max_usd,
            approved_cloud_caps=caps,
        )

    def authorize(self, options: RunOptions, decision: RoutingDecision) -> RunOptions:
        """Approve configured verification and any cloud fallback/review batch before dispatch."""
        if decision.fanout:
            raise RuntimeError("fan-out requires M7; advisory caps cannot authorize execution")
        verify = None
        if not (options.readonly or decision.readonly):
            verify = self.config.verify
            if not verify:
                raise RuntimeError("configure verify in agentstack.yaml before a write run")
            if not self.approve(
                f"Run configured verification: {redact(verify)}", "local command execution"
            ):
                raise RuntimeError("verification command was not approved; nothing dispatched")
        candidates = [a for a in decision.candidates if a != "local"]
        caps: dict[AgentName, float] = {a: options.approved_cloud_caps[a] for a in candidates}
        if caps:
            cap = max(caps.values())
            names = ", ".join(caps)
            allowed = self.approve(
                f"Allow {names} calls including fallback/review (CLI default models)",
                f"up to ${cap:.2f} task admission cap; actual prices may be unknown; "
                "Codex/Google have no native USD billing cap",
            )
            if not allowed:
                caps = {}
        self._approved = caps
        return options.model_copy(
            update={
                "dry_run": False,
                "approved_verify": verify,
                "approved_cloud_caps": caps,
            }
        )

    def confirm_paid(self, agent: AgentName, amount: float) -> bool:
        """Honor only this task's already-confirmed cloud batch and amount."""
        return agent in self._approved and amount <= self._approved[agent]


def telemetry_path() -> Path:
    """Return the global budget/history DB shared across projects."""
    return GLOBAL_DIR / "telemetry.db"


def build_runtime(
    repo: Path,
    config: Config,
    approve: Approval,
    *,
    adapters: Mapping[tuple[AgentName, int], Adapter] | None = None,
    local: LocalServices | None = None,
    db_path: Path | None = None,
    identities: Mapping[tuple[AgentName, int], tuple[str, str]] | None = None,
    progress: Callable[[TaskRecord], None] | None = None,
    learn: bool = True,
    evaluation_run_id: str | None = None,
) -> Runtime:
    """Compose real services, with injected adapters/local services for offline testing.

    A supplied adapters mapping disables automatic local/backend discovery. No constructor
    creates durable state; local discovery only reads hardware/registry data.
    """
    owned_local = local if adapters is not None else local or local_services(config, repo)
    try:
        return _compose(
            repo,
            config,
            approve,
            adapters,
            owned_local,
            db_path,
            identities,
            progress,
            learn,
            evaluation_run_id,
        )
    except BaseException:
        if owned_local is not None:
            owned_local.client.close()
        raise


def _compose(
    repo: Path,
    config: Config,
    approve: Approval,
    adapters: Mapping[tuple[AgentName, int], Adapter] | None,
    local: LocalServices | None,
    db_path: Path | None,
    identities: Mapping[tuple[AgentName, int], tuple[str, str]] | None,
    progress: Callable[[TaskRecord], None] | None,
    learn: bool,
    evaluation_run_id: str | None,
) -> Runtime:
    directory = managed_dir(repo)
    runs = directory / "runs"
    database = db_path or telemetry_path()
    tasks = JsonTaskStore(repo)
    telemetry = SqliteTelemetryStore(
        database, store_text=config.telemetry.store_text, evaluation_run_id=evaluation_run_id
    )
    available: dict[tuple[AgentName, int], Adapter] = dict(adapters or {})
    if adapters is None:
        available.update(
            {
                ("codex", 2): CodexAdapter(config.agents.codex, runs),
                ("google", 2): GoogleAdapter(
                    config.google_agent, config.agents.google, runs_dir=runs
                ),
                ("claude", 3): ClaudeCodeAdapter(
                    config.agents.claude, runs, trusted=config.is_repo_trusted(repo)
                ),
            }
        )
        if local is not None:
            available[("local", 0)] = LocalAnswer(local, config, runs)
            available[("local", 1)] = LocalWorker(local, config, runs)

    resolved = dict(identities or {})
    for key, adapter in available.items():
        if isinstance(adapter, FakeAdapter):
            resolved[key] = ("fake-script-v1", "agentstack-fake-v1")
    counter = ByteTokenCounter()
    text_service = LocalText(local.client) if local is not None else None
    mapper = RepositoryMapBuilder(text_service, counter)
    selector = ContextSelector(mapper, counter)
    briefs = BriefBuilder(text_service, counter)
    sessions = ContextSessions(tasks)
    measurements = SqliteContextMeasurementStore(database)

    def context_factory(state: RunState, options: ContextRunOptions) -> TaskContextFlow:
        return TaskContextFlow(
            state,
            config,
            mapper=mapper,
            selector=selector,
            briefs=briefs,
            sessions=sessions,
            measurements=measurements,
            adapters=available,
            identities=resolved,
            options=options,
        )

    def summarize(text: str, max_tokens: int, deadline: float | None) -> str:
        if local is None:
            raise RuntimeError("local summarizer unavailable")
        return local.client.chat(
            [
                {"role": "system", "content": "Summarize the verification failure. No tools."},
                {"role": "user", "content": text},
            ],
            effort="off",
            max_tokens=max_tokens,
            deadline=deadline,
        ).text

    # The callback is bound after the Director is composed; it is never invoked by construction.
    def confirm_paid(agent: AgentName, amount: float) -> bool:
        return runtime.confirm_paid(agent, amount)

    from agentstack.director.adaptive_runtime import AdaptiveLifecycle
    from agentstack.director.meta_router import MetaRouter
    from agentstack.telemetry.adaptive_metrics import SqliteAdaptiveMetricsStore
    from agentstack.telemetry.bandit import SqliteBanditStore

    evidence: EvidenceKind = "unverified"
    if available and all(isinstance(adapter, FakeAdapter) for adapter in available.values()):
        evidence = "fake"
    elif available and identities and all(key in identities for key in available):
        evidence = "live"
    adaptive = AdaptiveLifecycle(
        config,
        MetaRouter(config.routing.meta_router, random_value=random.random),
        SqliteBanditStore(database),
        SqliteAdaptiveMetricsStore(database),
        evidence=evidence,
        learn=learn,
    )
    director = Director(
        config=config,
        router=Router(config, local.client if local else None),
        budget=BudgetGuard(database, config.budgets, now=lambda: datetime.now().astimezone()),
        workspaces=WorktreeManager(tasks),
        tasks=tasks,
        verifier=CommandVerifier(runs),
        telemetry=telemetry,
        adapters=available,
        confirm_paid=confirm_paid,
        summarize=summarize,
        monotonic=time.monotonic,
        now=lambda: datetime.now(UTC),
        context_factory=context_factory,
        progress=progress,
        adaptive=adaptive,
    )
    runtime = Runtime(director, config, approve, local, evidence)
    return runtime
