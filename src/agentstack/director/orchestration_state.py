"""Mutable state of one `Director.run`: the persisted record, sessions and visited choices."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from agentstack.contracts import (
    AgentName,
    AgentResult,
    AttemptRecord,
    AttemptRole,
    RoutingContext,
    RunOptions,
    TaskRecord,
    TaskSpec,
    TaskStatus,
    TaskStore,
    TelemetryStore,
    WorkspaceHandle,
)
from agentstack.director.orchestration_fingerprint import FingerprintError, tree_fingerprint
from agentstack.director.orchestration_fingerprint import _paths as status_paths
from agentstack.director.orchestration_types import ChoiceKey, Clock
from agentstack.director.task_notes import TaskNotes, clip_words
from agentstack.workspace.git import git

if TYPE_CHECKING:
    from agentstack.director.context_flow import TaskContextFlow


class RunState:
    """Everything the lifecycle, dispatcher and reviewer share for a single task."""

    def __init__(
        self,
        *,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        cap: float,
        clock: Clock,
        record: TaskRecord,
        tasks: TaskStore,
        telemetry: TelemetryStore,
        progress: Callable[[TaskRecord], None] | None = None,
    ) -> None:
        self.task = task
        self.context = context
        self.options = options
        self.cap = cap
        self.clock = clock
        self.record = record
        self.readonly = options.readonly
        self.handle: WorkspaceHandle | None = None
        self.notes: TaskNotes | None = None
        self.context_flow: TaskContextFlow | None = None
        self.visited: set[ChoiceKey] = set()
        self.next_n = 1
        self.worker_calls = 0
        self._tasks = tasks
        self._telemetry = telemetry
        self._progress = progress
        self._sessions: dict[tuple[AgentName, AttemptRole, Path], str] = {}

    @property
    def cwd(self) -> Path:
        """The owned worktree once prepared; the canonical repository before that (tier 0)."""
        return self.handle.path if self.handle else self.context.repo_root

    def update(self, **changes: object) -> None:
        """Replace fields on the record, stamp it and persist it atomically."""
        self.record = self.record.model_copy(update={**changes, "updated_at": self.clock.now()})
        self._tasks.put(self.record)
        if self._progress is not None:
            with contextlib.suppress(Exception):
                self._progress(self.record)

    def set_status(self, status: TaskStatus) -> None:
        """Persist a lifecycle transition."""
        self.update(status=status)

    def fingerprint(self, timeout_s: float) -> str:
        """Seal source content separately from the exact-byte checked owned brief."""
        owned: tuple[str, ...] = ()
        if self.context_flow is not None and self.context_flow.delivered:
            self.context_flow.assert_intact()
            owned = (f".agentstack/briefs/{self.task.id}.md",)
        return tree_fingerprint(self.cwd, timeout_s=timeout_s, owned_artifacts=owned)

    def log_attempt(self, attempt: AttemptRecord) -> None:
        """Persist a new attempt, or replace the one with the same number (idempotent)."""
        kept = [a for a in self.record.attempts if a.n != attempt.n]
        self._telemetry.record_attempt(attempt)
        self.update(attempts=sorted([*kept, attempt], key=lambda a: a.n))

    def add_cost(self, agent: AgentName, result: AgentResult | None) -> None:
        """Add a settled call's cost; a cloud call with no reported cost makes the total unknown."""
        if result is not None and result.cost_usd is not None:
            self.update(known_cost_usd=self.record.known_cost_usd + result.cost_usd)
        elif agent != "local":
            self.update(has_unknown_cost=True)

    def remember_session(
        self, agent: AgentName, role: AttemptRole, result: AgentResult, tier: int = 0
    ) -> None:
        """Keep a clean call's session for the same provider, role and workspace."""
        if self.context_flow is not None:
            self.context_flow.remember(agent, role, tier, result)
        elif result.session_id and result.error_kind == "none":
            self._sessions[(agent, role, self.cwd.resolve())] = result.session_id

    def resume_for(self, agent: AgentName, role: AttemptRole, tier: int = 0) -> str | None:
        """The session to resume for this provider, role and workspace, if any."""
        if self.context_flow is not None:
            return self.context_flow.resume(agent, role, tier)
        return self._sessions.get((agent, role, self.cwd.resolve()))

    def routing_context(self) -> RoutingContext:
        """The context for the privacy guard: supplied paths plus every path attempts changed."""
        paths = [*self.context.paths, *self.changed_paths()]
        uncertain = self.context.privacy_uncertain
        if self.handle is not None:
            timeout = min(5.0, self.clock.remaining())
            status = git(
                self.cwd,
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                timeout_s=timeout,
            ).stdout
            live_paths = status_paths(status.encode("utf-8", errors="surrogateescape"))
            # A worker may commit its changes. HEAD-relative status then looks clean, but
            # the next provider must still inspect everything changed since this task began.
            changed = git(
                self.cwd,
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                self.handle.base_commit,
                "--",
                ".",
                ":(exclude).agentstack",
                timeout_s=min(5.0, self.clock.remaining()),
            ).stdout
            live_paths += [name for name in changed.split("\0") if name]
            paths += live_paths
            # Deleted paths can still expose their former content in a provider's diff.
            # We cannot scan a missing file, so that uncertainty must keep the task local.
            uncertain |= any(
                not (self.cwd / name).exists() and not (self.cwd / name).is_symlink()
                for name in live_paths
            )
        return self.context.model_copy(
            update={
                "repo_root": self.handle.path if self.handle else self.context.repo_root,
                "paths": list(dict.fromkeys(paths)),
                "privacy_uncertain": uncertain,
                "base_commit": self.handle.base_commit if self.handle else self.context.base_commit,
            }
        )

    def changed_paths(self) -> list[str]:
        """Every path an attempt reported changing, for the privacy check."""
        return sorted({p for a in self.record.attempts for p in a.result.files_changed})

    def finish(self, status: TaskStatus, stop_reason: str | None, summary: str = "") -> TaskRecord:
        """Record the terminal state (attempts and budgets are already recorded) and return it."""
        if status is TaskStatus.PASSED and self.handle is not None and not self.readonly:
            try:
                current = self.fingerprint(self.clock.remaining())
            except FingerprintError:
                current = None
            if current is None or current != self.record.verified_fingerprint:
                status = TaskStatus.FAILED
                stop_reason = "workspace_changed_after_verification: result is not approved"
                self.update(review_passed=False)
        changes: dict[str, object] = {"status": status, "stop_reason": stop_reason}
        if summary:
            changes["summary"] = clip_words(summary, 150)
        self.update(**changes)
        self._telemetry.finish(self.record)
        return self.record
