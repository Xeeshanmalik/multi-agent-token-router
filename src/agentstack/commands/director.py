"""M3 command handlers: run/plan, state inspection, and explicit managed merge/discard."""

import sqlite3
import uuid
from pathlib import Path
from typing import NoReturn

import typer
from pydantic import ValidationError

from agentstack.adapters._common import redact
from agentstack.config import ConfigError, load_config
from agentstack.consent import confirm
from agentstack.contracts import (
    AgentName,
    RoutingDecision,
    RunOptions,
    TaskRecord,
    TaskSpec,
    TaskStatus,
)
from agentstack.director import runtime as composition
from agentstack.director.runtime_context import repository_root, routing_context
from agentstack.telemetry.db import SqliteTelemetryStore
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager

_ERRORS = (RuntimeError, ValueError, OSError, sqlite3.Error, ConfigError, ValidationError)


def _fail(exc: Exception) -> NoReturn:
    typer.echo(f"Error: {redact(str(exc))}", err=True)
    raise typer.Exit(1) from exc


def _approve(action: str, cost: str) -> bool:
    return confirm(action, cost, yes=False)


def _decision(decision: RoutingDecision, options: RunOptions) -> None:
    quote = 0.0 if decision.agent == "local" else options.approved_cloud_caps.get(decision.agent)
    amount = "unknown" if quote is None else f"${quote:.2f} reservation quote/call"
    typer.echo(
        f"Route: {decision.agent} tier {decision.tier}; readonly={decision.readonly}; {amount}"
    )
    for reason in decision.reasons:
        typer.echo(f"  {redact(reason)}")


def _record(record: TaskRecord, *, detail: bool) -> None:
    agent = record.decision.agent if record.decision else "unrouted"
    cost = f"${record.known_cost_usd:.4f} known"
    if record.has_unknown_cost:
        cost += "; additional cost unknown"
    typer.echo(f"{record.id}  {record.status.value}  {agent}  {cost}")
    if not detail:
        return
    if record.summary:
        typer.echo(redact(record.summary))
    if record.stop_reason:
        typer.echo(redact(record.stop_reason))
    if record.workspace is not None:
        typer.echo(f"Worktree: {record.workspace.path}")
    if record.status is TaskStatus.PASSED and record.workspace and not record.workspace.readonly:
        typer.echo(f"Merge with: agentstack merge {record.id}")


def run_task(
    text: str, agent: AgentName | None, *, dry_run: bool, readonly: bool, max_usd: float | None
) -> None:
    """Plan, authorize and execute one task, or print a side-effect-free routing decision."""
    runtime: composition.Runtime | None = None
    try:
        repo = repository_root(Path.cwd())
        config = load_config(repo)
        task = TaskSpec(id=f"task-{uuid.uuid4().hex[:16]}", text=text)
        context = routing_context(repo, task.timeout_s)
        runtime = composition.build_runtime(repo, config, _approve)
        options = runtime.preview_options(agent=agent, readonly=readonly, max_usd=max_usd)
        decision = runtime.director.plan(task, context, options)
        _decision(decision, options)
        if dry_run:
            if decision.fanout:
                typer.echo("Fan-out is not built yet; it arrives in M7.", err=True)
                raise typer.Exit(3)
            return
        if decision.fanout:
            result = runtime.director.record_fanout(task, context, options, decision)
        else:
            options = runtime.authorize(options, decision)
            result = runtime.director.run(task, context, options)
        _record(result, detail=True)
        if result.workspace is not None:
            from agentstack.workspace.git import git

            stat = git(result.workspace.path, "diff", "--stat", timeout_s=5).stdout.strip()
            if stat:
                typer.echo(redact(stat))
        if result.stop_reason == "fanout_requires_m7":
            typer.echo("Fan-out is not built yet; it arrives in M7.", err=True)
            raise typer.Exit(3)
        if result.status is not TaskStatus.PASSED:
            raise typer.Exit(1)
    except KeyboardInterrupt:
        typer.echo("Interrupted; task state and outstanding costs are retained.", err=True)
        raise typer.Exit(130) from None
    except typer.Exit:
        raise  # Click's Exit inherits RuntimeError; preserve explicit milestone/failure codes.
    except _ERRORS as exc:
        _fail(exc)
    finally:
        if runtime is not None:
            runtime.close()


def show_status(task_id: str | None) -> None:
    """Read task state without probing adapters, initializing a DB, or starting a model."""
    try:
        store = JsonTaskStore(repository_root(Path.cwd()))
        records = [store.get(task_id)] if task_id is not None else store.list()
        if not records:
            typer.echo("No tasks recorded.")
        for record in records:
            _record(record, detail=task_id is not None)
    except KeyError:
        _fail(ValueError(f"unknown task {task_id!r}"))
    except _ERRORS as exc:
        _fail(exc)


def change_workspace(task_id: str, *, discard: bool) -> None:
    """Apply the user's explicit merge/discard request to exactly one owned task workspace."""
    try:
        repo = repository_root(Path.cwd())
        store = JsonTaskStore(repo)
        record = store.get(task_id)
        if record.repo_root != repo or record.workspace is None:
            raise RuntimeError("task has no owned worktree in this repository")
        manager = WorktreeManager(store)
        if discard:
            manager.discard(record.workspace)
        else:
            manager.merge(record.workspace)
        updated = store.get(task_id)
        database = composition.telemetry_path()
        if database.is_file():
            try:
                SqliteTelemetryStore(database).finish(updated)
            except (KeyError, sqlite3.Error, OSError, RuntimeError) as exc:
                typer.echo(
                    f"Workspace updated; telemetry update failed: {type(exc).__name__}", err=True
                )
        _record(updated, detail=True)
    except KeyError:
        _fail(ValueError(f"unknown task {task_id!r}"))
    except _ERRORS as exc:
        _fail(exc)
