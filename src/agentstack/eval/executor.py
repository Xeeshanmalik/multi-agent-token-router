"""Coordinator-only golden execution in disposable local clones and owned task worktrees."""

import contextlib
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from agentstack.adapters._common import redact
from agentstack.cancellation import check_cancelled
from agentstack.config import Config
from agentstack.contracts import (
    EvidenceKind,
    GoldenExecutionRequest,
    GoldenExecutionResult,
    GoldenSet,
    TaskRecord,
    TaskSpec,
    TaskStatus,
)
from agentstack.director import runtime as composition
from agentstack.director.runtime import Approval, Runtime
from agentstack.director.runtime_context import routing_context
from agentstack.director.verify import CommandVerifier
from agentstack.workspace.git import git
from agentstack.workspace.state import JsonTaskStore
from agentstack.workspace.worktrees import WorktreeManager


class EvalRuntimeFactory(Protocol):
    """Testing injection preserves coordinator ownership of admission and learning mode."""

    def __call__(
        self,
        repo: Path,
        config: Config,
        approve: Approval,
        *,
        db_path: Path | None = None,
        learn: bool = True,
        evaluation_run_id: str | None = None,
    ) -> Runtime: ...


def validate_refs(repo: Path, suite: GoldenSet) -> None:
    """Require every full commit to exist locally before approval, cloning or execution."""
    for ref in {case.repo_ref for case in suite.cases}:
        check_cancelled()
        if (
            git(repo, "cat-file", "-t", ref, timeout_s=5, max_output_bytes=1024).stdout.strip()
            != "commit"
        ):
            raise ValueError("golden ref must identify a local commit")


class LocalGoldenExecutor:
    """A single approved batch; no constructor probes, worktrees, models or durable writes."""

    def __init__(
        self,
        repo: Path,
        config: Config,
        suite: GoldenSet,
        *,
        run_id: str,
        paid_approved: bool,
        approve_verify: Callable[[str], bool],
        database: Path | None = None,
        runtime_factory: EvalRuntimeFactory = composition.build_runtime,
        evidence: EvidenceKind = "unverified",
    ) -> None:
        self._repo, self._config = repo, config.model_copy(deep=True)
        self._suite, self._run_id = suite, run_id
        self._paid, self._ask = paid_approved is True, approve_verify
        self._database, self._factory = database, runtime_factory
        self.evidence = evidence
        self._approved: set[str] = set()
        self._started: set[str] = set()
        self._lock = threading.Lock()

    def approve_verify(self, command: str) -> bool:
        """Record only exact commands belonging to the batch after fresh human approval."""
        if command not in {case.verify for case in self._suite.cases}:
            return False
        approved = self._ask(command) is True
        if approved:
            self._approved.add(command)
        return approved

    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult:
        """Run a matching approved case once, with ordinary runtime privacy/budget guards."""
        check_cancelled()
        if not self._paid or request.run_id != self._run_id:
            raise PermissionError("golden batch is not approved")
        case = next((c for c in self._suite.cases if c.id == request.case.id), None)
        if case != request.case or case.verify not in self._approved:
            raise PermissionError("golden case or verification is not approved")
        with self._lock:
            if case.id in self._started:
                raise PermissionError("golden case was already attempted")
            self._started.add(case.id)
        started = time.monotonic()
        task_id = "eval-" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory(prefix="agentstack-eval-") as directory:
            clone = Path(directory) / "repo"
            git(
                self._repo,
                "clone",
                "--local",
                "--no-hardlinks",
                "--no-checkout",
                "--",
                str(self._repo),
                str(clone),
                timeout_s=120,
                max_output_bytes=16384,
            )
            check_cancelled()
            git(clone, "checkout", "--detach", case.repo_ref, timeout_s=30, max_output_bytes=16384)
            config = self._config.model_copy(deep=True, update={"verify": case.verify})

            def approve(action: str, cost: str) -> bool:
                if action.startswith("Run configured verification:"):
                    return action == f"Run configured verification: {redact(case.verify)}"
                return self._paid

            runtime: Runtime | None = None
            try:
                check_cancelled()
                runtime = self._factory(
                    clone,
                    config,
                    approve,
                    db_path=self._database,
                    learn=False,
                    evaluation_run_id=self._run_id,
                )
                task = TaskSpec(id=task_id, text=case.task)
                context = routing_context(clone, task.timeout_s)
                options = runtime.preview_options(agent=None, readonly=case.readonly, max_usd=None)
                decision = runtime.director.plan(task, context, options)
                if decision.fanout:
                    record = runtime.director.record_fanout(task, context, options, decision)
                else:
                    options = runtime.authorize(options, decision)
                    record = runtime.director.run(task, context, options)
                return self._receipt(record, runtime, case.verify, clone, started, task.timeout_s)
            finally:
                if runtime is not None:
                    runtime.close()
                if sys.exception() is not None:
                    with contextlib.suppress(Exception):
                        self._cleanup(clone, task_id)
                else:
                    self._cleanup(clone, task_id)

    @staticmethod
    def _cleanup(clone: Path, task_id: str) -> None:
        store = JsonTaskStore(clone)
        try:
            record = store.get(task_id)
        except KeyError:
            return
        if record.workspace is not None:
            WorktreeManager(store).discard(record.workspace)

    def _receipt(
        self,
        record: TaskRecord,
        runtime: Runtime,
        verify: str,
        clone: Path,
        started: float,
        timeout: float,
    ) -> GoldenExecutionResult:
        attempts = record.attempts
        workers = [a for a in attempts if a.role in ("worker", "tier0")]
        last = workers[-1] if workers else None
        verified = last.verification.passed if last is not None and last.verification else None
        if record.status is not TaskStatus.PASSED and workers:
            verified = False
        if record.status is TaskStatus.PASSED and verified is None:
            check_cancelled()
            remaining = timeout - (time.monotonic() - started)
            if remaining > 0:
                workspace = record.workspace.path if record.workspace else clone
                verified = (
                    CommandVerifier(clone / ".agentstack" / "eval-verify")
                    .run(workspace, verify, remaining)
                    .passed
                )
        passed = record.status is TaskStatus.PASSED and verified is True
        inputs = [a.result.tokens_in for a in attempts]
        outputs = [a.result.tokens_out for a in attempts]
        return GoldenExecutionResult(
            task_id=record.id,
            evidence=runtime.evidence,
            status="passed" if passed else "failed",
            executed=bool(attempts),
            initial_tier=record.decision.tier if record.decision else None,
            final_tier=last.decision.tier if last else None,
            verified_pass=verified,
            known_cost_usd=record.known_cost_usd,
            has_unknown_cost=record.has_unknown_cost,
            tokens_in=sum(v for v in inputs if v is not None)
            if inputs and None not in inputs
            else None,
            tokens_out=sum(v for v in outputs if v is not None)
            if outputs and None not in outputs
            else None,
            duration_s=max(time.monotonic() - started, 0.0),
            error_code="none" if passed else "unverified" if verified is None else "runtime_error",
        )
