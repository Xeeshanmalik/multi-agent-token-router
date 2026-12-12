"""The attempt ladder: tier-0 answer or worker, verification, review, lateral and escalation."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from agentstack.config import Config
from agentstack.contracts import (
    AGENT_NAMES,
    AttemptRecord,
    AttemptRole,
    RoutingDecision,
    TaskRecord,
    TaskSpec,
    TaskStatus,
    TelemetryStore,
    Verifier,
    WorkspaceManager,
)
from agentstack.director.dispatcher import Dispatcher
from agentstack.director.orchestration_choices import escalate, first_choice, lateral
from agentstack.director.orchestration_eligibility import Eligibility, Verdict
from agentstack.director.orchestration_fingerprint import FingerprintError
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestration_types import PROVIDER_ERRORS, ChoiceKey, Key
from agentstack.director.review import Reviewer
from agentstack.director.task_notes import (
    NOTES_SUBDIR,
    TaskNotes,
    clip_words,
    summarize_failure,
)

StepKind = Literal["passed", "failed", "provider_error", "refused", "stop"]


@dataclass(frozen=True)
class Step:
    """What one attempt amounted to; `stop` ends the task with `reason` as its stop reason."""

    kind: StepKind
    reason: str = ""


def _role(key: Key) -> AttemptRole:
    return "tier0" if key[1] == 0 else "worker"


def _visited(key: Key) -> ChoiceKey:
    return (key[0], key[1], _role(key))


class Ladder:
    """Drives one task's attempts after routing; every exit records a terminal state."""

    def __init__(
        self,
        *,
        config: Config,
        eligibility: Eligibility,
        dispatcher: Dispatcher,
        workspaces: WorkspaceManager,
        verifier: Verifier,
        telemetry: TelemetryStore,
        summarize: Callable[[str, int, float | None], str],
    ) -> None:
        self._config = config
        self._eligibility = eligibility
        self._dispatcher = dispatcher
        self._workspaces = workspaces
        self._verifier = verifier
        self._telemetry = telemetry
        self._summarize = summarize
        self._reviewer = Reviewer(
            config=config,
            eligibility=eligibility,
            dispatcher=dispatcher,
            telemetry=telemetry,
            guard_text=self.guard_spec,
        )

    def guard_spec(self, state: RunState, text: str) -> TaskSpec:
        """What the privacy guard must scan: the prompt plus the notes the provider will read."""
        notes = state.notes.render() if state.notes and state.notes.has_failure else ""
        if state.context_flow is not None:
            text = state.context_flow.guard_text(text)
        return TaskSpec(
            id=state.task.id,
            text=f"{text}\n{notes}".strip(),
            timeout_s=max(state.clock.remaining(), 0.001),
        )

    def run(
        self, state: RunState, decision: RoutingDecision, verdict: Verdict, floor: int
    ) -> TaskRecord:
        """Attempt the routed choice, then lateral/escalated choices, until a terminal state."""
        state.notes = TaskNotes(
            state.context.repo_root.resolve() / NOTES_SUBDIR, state.task.id, state.task.text
        )
        max_calls = (self._config.routing.max_escalations + 1) * len(AGENT_NAMES)
        key = first_choice(decision, self._unvisited(state, verdict))
        if key is None:
            return self._stop(state, "no_adapter: no adapter can run the routed choice")
        if key != (decision.agent, decision.tier):
            decision = self._decision(
                state, key, verdict, f"routed tier {decision.tier} has no usable adapter"
            )
        while True:
            if state.clock.expired():
                return self._stop(state, "deadline_exceeded: task deadline reached")
            if state.worker_calls >= max_calls:
                return self._stop(state, "attempts_exhausted: attempt bound reached")
            step, attempt = self._attempt(state, key, decision)
            if step.kind == "stop":
                return self._stop(state, step.reason)
            if step.kind == "passed" and attempt is not None:
                step = self._finish_or_review(state, attempt)
                if step.kind == "passed":
                    return state.record
                if step.kind == "stop":
                    return self._stop(state, step.reason)
            nxt = self._next(state, key, step, floor)
            if isinstance(nxt, str):
                return self._stop(state, nxt)
            key, decision = nxt

    def _unvisited(self, state: RunState, verdict: Verdict) -> list[Key]:
        return [k for k in self._eligibility.usable(verdict) if _visited(k) not in state.visited]

    def _decision(
        self, state: RunState, key: Key, verdict: Verdict, reason: str
    ) -> RoutingDecision:
        base = state.record.decision
        decision = RoutingDecision(
            task_id=state.task.id,
            layer="policy",
            agent=key[0],
            tier=key[1],
            readonly=state.readonly,
            candidates=list(verdict.allowed),
            reasons=[reason],
            classifier=base.classifier if base else None,
            estimated_cost_usd=self._dispatcher.estimate(state, key[0]),
        )
        self._telemetry.record_decision(decision)
        return decision

    def _stop(self, state: RunState, reason: str) -> TaskRecord:
        if state.context_flow is not None:
            state.context_flow.flush()
        last = state.record.attempts[-1].result.summary if state.record.attempts else ""
        return state.finish(TaskStatus.FAILED, reason, last)

    def _next(
        self, state: RunState, current: Key, step: Step, floor: int
    ) -> tuple[Key, RoutingDecision] | str:
        """Pick the next choice (lateral first after a provider error) or return a stop reason."""
        if state.clock.expired():
            return "deadline_exceeded: task deadline reached before fallback"
        spec = self.guard_spec(state, state.task.text)
        verdict = self._eligibility.check(spec, state.routing_context(), state.options, state.cap)
        if state.clock.expired():
            return "deadline_exceeded: task deadline reached during fallback eligibility"
        usable = self._unvisited(state, verdict)
        if step.kind in ("provider_error", "refused"):
            other = lateral(current, usable, self._config.routing.lateral, floor)
            if other is not None:
                reason = f"lateral fallback after {step.reason}"
                return other, self._decision(state, other, verdict, reason)
        higher = escalate(current[1], usable, self._config.routing.ladder)
        if higher is None:
            return f"{verdict.stop_reason()}; last attempt: {step.reason}"
        limit = self._config.routing.max_escalations
        if state.record.escalations >= limit:
            return (
                f"max_escalations: stopped after {limit} escalation(s); last failure: {step.reason}"
            )
        count = state.record.escalations + 1
        state.update(escalations=count, status=TaskStatus.ESCALATED)
        reason = f"escalation {count}/{limit} after {step.reason}"
        return higher, self._decision(state, higher, verdict, reason)

    def _ensure_workspace(self, state: RunState) -> Step | None:
        if state.handle is not None:
            return None
        try:
            handle = self._workspaces.prepare(
                state.context.repo_root, state.task.id, state.readonly
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return Step("stop", f"workspace_unavailable: {type(exc).__name__}")
        if state.readonly and not handle.readonly:
            return Step("stop", "workspace_unavailable: a read-only task got a writable worktree")
        state.handle = handle
        state.update(workspace=handle)
        return None

    def _worker_spec(self, state: RunState) -> TaskSpec | Step:
        if state.context_flow is not None:
            return state.context_flow.spec(state.task.text)
        text, brief = state.task.text, None
        if state.notes is not None and state.notes.has_failure:
            try:
                brief = state.notes.write()
            except OSError as exc:
                return Step("stop", f"notes_unavailable: {type(exc).__name__}")
            text += (
                f"\n\nRead the task notes at {brief} first: they summarize earlier attempts "
                "and the last failure."
            )
        return TaskSpec(
            id=state.task.id,
            text=text,
            brief_path=brief,
            max_usd=state.task.max_usd,
            timeout_s=state.task.timeout_s,
        )

    def _attempt(
        self, state: RunState, key: Key, decision: RoutingDecision
    ) -> tuple[Step, AttemptRecord | None]:
        role = _role(key)
        state.visited.add(_visited(key))
        if role == "worker":
            failure = self._ensure_workspace(state)
            if failure is not None:
                return failure, None
        spec = self._worker_spec(state)
        if isinstance(spec, Step):
            return spec, None
        if state.context_flow is not None:
            verdict = self._eligibility.check(
                self.guard_spec(state, spec.text), state.routing_context(), state.options, state.cap
            )
            if key[0] not in verdict.allowed:
                return Step("refused", verdict.stop_reason()), None
        state.set_status(TaskStatus.RUNNING)
        outcome = self._dispatcher.call(
            state,
            spec=spec,
            decision=decision,
            key=key,
            role=role,
            readonly=state.readonly or role == "tier0",
        )
        attempt = outcome.attempt
        if attempt is None:
            if outcome.code == "deadline":
                return Step("stop", f"deadline_exceeded: {outcome.reason}"), None
            if outcome.code == "budget":
                self._eligibility.budget_denied.add(key[0])
            return Step("refused", f"{key[0]} refused: {outcome.reason}"), None
        state.worker_calls += 1
        return self._judge(state, key, attempt), attempt

    def _note(self, state: RunState, attempt: AttemptRecord, outcome: str) -> None:
        result, decision = attempt.result, attempt.decision
        files = ", ".join(result.files_changed[:5])
        line = f"#{attempt.n} {decision.agent} tier {decision.tier} {attempt.role}: {outcome}"
        if state.notes is not None:
            state.notes.add_result(
                f"{line}. {result.summary}" + (f" Files: {files}." if files else "")
            )

    def _judge(self, state: RunState, key: Key, attempt: AttemptRecord) -> Step:
        result = attempt.result
        if result.error_kind in PROVIDER_ERRORS:
            self._note(state, attempt, f"provider error ({result.error_kind})")
            return Step("provider_error", f"{key[0]} {result.error_kind}")
        complete = result.ok and result.error_kind == "none" and result.worker_status == "done"
        if not complete:
            status = result.worker_status or "no status"
            reason = f"{key[0]} did not complete the work ({result.error_kind}, {status})"
            if state.context_flow is not None:
                state.context_flow.set_failure(result.summary or reason)
            self._note(state, attempt, "not completed")
            if state.notes is not None:
                state.notes.set_failure(clip_words(result.summary or reason, 80))
            return Step("failed", reason)
        if attempt.role == "tier0":
            return Step("passed")
        if state.readonly:
            if result.files_changed:
                self._note(state, attempt, "read-only run reported file changes")
                if state.notes is not None:
                    state.notes.set_failure("A read-only run must not change files.")
                return Step("failed", f"{key[0]} changed files in a read-only run")
            return Step("passed")
        return self._verify(state, key, attempt)

    def _verify(self, state: RunState, key: Key, attempt: AttemptRecord) -> Step:
        command = state.options.approved_verify
        if command is None:
            return Step(
                "stop",
                "verification_not_approved: no approved verification command; "
                "a write result cannot be accepted without one",
            )
        remaining = state.clock.remaining()
        if remaining <= 0:
            return Step("stop", "deadline_exceeded: no time left to verify")
        state.set_status(TaskStatus.VERIFYING)
        try:
            verify = self._verifier.run(state.cwd, command, remaining)
        except (OSError, subprocess.SubprocessError) as exc:
            return Step("stop", f"verification_error: {type(exc).__name__}")
        state.log_attempt(attempt.model_copy(update={"verification": verify}))
        if verify.passed:
            try:
                fingerprint = state.fingerprint(state.clock.remaining())
            except FingerprintError:
                return Step(
                    "stop", "verification_fingerprint_unavailable: cannot bind verified files"
                )
            state.update(verified_fingerprint=fingerprint)
            return Step("passed")
        if state.context_flow is not None:
            state.context_flow.set_failure(verify.failure_tail)
            text = clip_words(verify.failure_tail[-1200:], 80)
        else:
            text = summarize_failure(verify.failure_tail, self._summarize, state.clock)
        if verify.timed_out and not text:
            text = "The verification command timed out."
        if state.notes is not None:
            state.notes.set_failure(text or "The verification command failed.")
        self._note(state, attempt, "verification failed")
        return Step("failed", f"verification failed after {key[0]}")

    def _finish_or_review(self, state: RunState, attempt: AttemptRecord) -> Step:
        if state.context_flow is not None:
            state.context_flow.flush()
        worker = next(a for a in state.record.attempts if a.n == attempt.n)
        if not state.record.requires_review:
            state.finish(TaskStatus.PASSED, None, worker.result.summary)
            return Step("passed")
        state.set_status(TaskStatus.REVIEWING)
        verdict = self._reviewer.review(state, worker)
        if verdict.kind == "approved":
            state.log_attempt(worker.model_copy(update={"review_passed": True}))
            state.update(review_passed=True)
            state.finish(TaskStatus.PASSED, None, worker.result.summary)
            return Step("passed")
        if verdict.kind == "blocking":
            if state.context_flow is not None:
                state.context_flow.set_failure(verdict.findings)
            state.log_attempt(worker.model_copy(update={"review_passed": False}))
            state.update(review_passed=False)
            if state.notes is not None:
                state.notes.set_failure(verdict.findings)
                self._note(state, worker, "blocked by review")
            return Step("failed", verdict.reason)
        if verdict.kind == "mutated":
            state.update(review_passed=False)
            return Step(
                "stop", f"reviewer_mutated: {verdict.reason}; the diff is kept for diagnosis"
            )
        return Step("stop", f"review_unavailable: {verdict.reason}; the work is not approved")
