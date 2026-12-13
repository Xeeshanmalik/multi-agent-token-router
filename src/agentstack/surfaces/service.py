"""Coordinator-owned terminal/MCP facade over unchanged runtime admission and workspace seals."""

import contextlib
import sqlite3
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from agentstack.cancellation import RequestCancelledError, check_cancelled
from agentstack.config import Config, ConfigError, load_config
from agentstack.contracts import (
    AgentName,
    ApprovalRequest,
    StatsService,
    SurfaceApproval,
    SurfaceEvent,
    SurfaceProgress,
    SurfaceRequest,
    SurfaceResponse,
    TaskRecord,
    TaskSpec,
    TaskStatus,
)
from agentstack.director import runtime as composition
from agentstack.director.orchestrator import NoEligibleRouteError
from agentstack.director.routing_secrets import redact
from agentstack.director.runtime_context import repository_root, routing_context
from agentstack.surfaces.views import brief_text, external_allowed, task_view
from agentstack.telemetry.db import SqliteTelemetryStore
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager

RuntimeFactory = Callable[
    [Path, Config, composition.Approval, Callable[[TaskRecord], None]], composition.Runtime
]


def _default_runtime(
    repo: Path,
    config: Config,
    approve: composition.Approval,
    progress: Callable[[TaskRecord], None],
) -> composition.Runtime:
    return composition.build_runtime(repo, config, approve, progress=progress)


class RuntimeSurfaceService:
    """An injected surface cannot alter root, channel, verification or budget authority."""

    def __init__(
        self,
        repo: Path,
        *,
        channel: Literal["terminal", "mcp"] = "terminal",
        runtime_factory: RuntimeFactory | None = None,
        stats: StatsService | None = None,
    ) -> None:
        self._repo = repo.resolve()
        self._external = channel == "mcp"
        self._factory = runtime_factory or _default_runtime
        self._stats = stats

    def call(
        self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
    ) -> SurfaceResponse:
        """Perform one validated operation, with default-deny runtime-generated approvals."""
        try:
            check_cancelled()
            if set(request.__dict__) - set(SurfaceRequest.model_fields):
                raise ValueError("unexpected request fields")
            request = SurfaceRequest.model_validate_json(request.model_dump_json())
            if request.action == "stats":
                stats = self._stats
                if stats is None:
                    from agentstack.reporting.stats import TelemetryStats

                    budgets: dict[AgentName, float] | None = None
                    try:
                        limits = load_config(self._repo).budgets.usd_per_day
                        budgets = {
                            "claude": limits.claude,
                            "codex": limits.codex,
                            "google": limits.google,
                        }
                    except (ConfigError, OSError, ValueError):
                        pass
                    stats = TelemetryStats(composition.telemetry_path(), budgets=budgets)
                return SurfaceResponse(ok=True, stats=stats.report(request.since))
            repo = repository_root(self._repo)
            config = load_config(repo)
            if request.action in ("route", "delegate"):
                return self._run(repo, config, request, approve, progress)
            store = JsonTaskStore(repo)
            if request.action == "status":
                records = [store.get(request.task_id)] if request.task_id else list(store.list())
                return SurfaceResponse(
                    ok=True,
                    tasks=[task_view(repo, r, config, external=self._external) for r in records],
                )
            assert request.task_id is not None  # noqa: S101
            record = store.get(request.task_id)
            if record.repo_root != repo:
                raise ValueError("foreign task")
            if request.action == "brief":
                rendition = brief_text(repo, record)
                if self._external and not external_allowed(repo, record, config, rendition.text):
                    return SurfaceResponse(
                        ok=False, message="Brief retained locally by privacy policy."
                    )
                return SurfaceResponse(
                    ok=True, brief=rendition.model_copy(update={"text": redact(rendition.text)})
                )
            if record.workspace is None:
                return SurfaceResponse(ok=False, message="Task has no owned workspace.")
            if (
                approve(
                    ApprovalRequest(
                        action=f"Merge verified task {record.id} into this repository",
                        cost="source changes; no provider call",
                    )
                )
                is not True
            ):
                return SurfaceResponse(
                    ok=False, needs_approval=True, message="Merge approval declined or unavailable."
                )
            WorktreeManager(store).merge(record.workspace)
            updated = store.get(record.id)
            database = composition.telemetry_path()
            message = "Task merged."
            if database.is_file():
                try:
                    SqliteTelemetryStore(database).finish(updated)
                except (OSError, RuntimeError, KeyError, sqlite3.Error):
                    message = "Task merged; telemetry refresh unavailable."
            return SurfaceResponse(
                ok=True,
                message=message,
                task=task_view(repo, updated, config, external=self._external),
            )
        except KeyError:
            return SurfaceResponse(ok=False, message="Unknown task.")
        except NoEligibleRouteError as exc:
            category = exc.stop_reason.split(":", 1)[0][:100]
            return SurfaceResponse(ok=False, message=f"Routing unavailable: {category}.")
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return SurfaceResponse(
                ok=False, message="Operation failed; inspect local configuration or task state."
            )

    def _run(
        self,
        repo: Path,
        config: Config,
        request: SurfaceRequest,
        approve: SurfaceApproval,
        progress: SurfaceProgress,
    ) -> SurfaceResponse:
        denied = False

        def admission(action: str, cost: str) -> bool:
            nonlocal denied
            allowed = approve(ApprovalRequest(action=action, cost=cost)) is True
            denied |= not allowed
            return allowed

        def emit(event: SurfaceEvent) -> None:
            with contextlib.suppress(Exception, RequestCancelledError):
                progress(event)

        def observe(record: TaskRecord) -> None:
            phase: Literal["routing", "routed", "running", "completed", "failed"] = "running"
            if record.status is TaskStatus.ROUTING:
                phase = "routing"
            elif record.status in (TaskStatus.PASSED, TaskStatus.MERGED):
                phase = "completed"
            elif record.status is TaskStatus.FAILED:
                phase = "failed"
            emit(
                SurfaceEvent(
                    phase=phase,
                    message=record.status.value,
                    agent=record.decision.agent if record.decision else None,
                )
            )

        runtime = self._factory(repo, config, admission, observe)
        try:
            assert request.task is not None  # noqa: S101
            task = TaskSpec(id=f"task-{uuid.uuid4().hex[:16]}", text=request.task)
            context = routing_context(repo, task.timeout_s)
            options = runtime.preview_options(
                agent=request.agent, readonly=request.readonly, max_usd=None
            )
            emit(SurfaceEvent(phase="routing", message="Evaluating route"))
            decision = runtime.director.plan(task, context, options)
            quote = (
                0.0
                if decision.agent == "local"
                else options.approved_cloud_caps.get(decision.agent)
            )
            emit(
                SurfaceEvent(
                    phase="routed",
                    agent=decision.agent,
                    message=(
                        f"{decision.agent} tier {decision.tier}; reservation quote {quote}; "
                        "actual cost may be unknown"
                    ),
                )
            )
            shown = (
                decision.model_copy(
                    update={"classifier": None, "reasons": ["Route evaluated under local policy."]}
                )
                if self._external
                else decision
            )
            if request.action == "route":
                return SurfaceResponse(ok=True, decision=shown)
            if decision.fanout:
                return SurfaceResponse(ok=False, decision=shown, message="Fan-out arrives in M7.")
            try:
                options = runtime.authorize(options, decision)
            except RuntimeError:
                if denied:
                    return SurfaceResponse(
                        ok=False,
                        needs_approval=True,
                        message="Approval declined or unavailable; nothing dispatched.",
                    )
                raise
            if denied:
                return SurfaceResponse(
                    ok=False,
                    needs_approval=True,
                    message="Approval declined or unavailable; nothing dispatched.",
                )
            result = runtime.director.run(task, context, options)
            return SurfaceResponse(
                ok=result.status is TaskStatus.PASSED,
                decision=shown,
                message=(result.stop_reason or "").split(":", 1)[0][:100]
                if self._external
                else redact(result.stop_reason or "")[:1000],
                task=task_view(repo, result, config, external=self._external),
            )
        finally:
            runtime.close()
