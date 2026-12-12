"""Independent high-risk review by a different provider, read-only, with mutation detection."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from agentstack.config import Config
from agentstack.contracts import (
    AgentName,
    AttemptRecord,
    RoutingDecision,
    TaskSpec,
    TelemetryStore,
)
from agentstack.director.dispatcher import Dispatcher
from agentstack.director.orchestration_choices import reviewer as pick_reviewer
from agentstack.director.orchestration_eligibility import Eligibility
from agentstack.director.orchestration_fingerprint import FingerprintError
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestration_types import PROVIDER_ERRORS, Key
from agentstack.director.task_notes import clip_words

VerdictKind = Literal["approved", "blocking", "unavailable", "mutated"]
_BLOCKING = "blocking"
_FINGERPRINT_S = 10.0

REVIEW_INSTRUCTIONS = (
    "Independent read-only review. Inspect the changes in this worktree against the task "
    "below. Do not modify, create, delete or commit anything. List every problem that must be "
    "fixed before merging as a follow-up that starts with 'BLOCKING:'. End with status 'done' "
    "only if the review is complete; use 'partial' if you could not finish it.\n\nTask:\n"
)


@dataclass(frozen=True)
class ReviewVerdict:
    """The outcome of a review round; only `approved` may lead to a passed task."""

    kind: VerdictKind
    reason: str
    findings: str = ""


def blocking_findings(followups: list[str]) -> list[str]:
    """Follow-ups the reviewer marked as blocking."""
    return [f for f in followups if f.lstrip().lower().startswith(_BLOCKING)]


class Reviewer:
    """Tries eligible different-provider reviewers until one returns a decisive review."""

    def __init__(
        self,
        *,
        config: Config,
        eligibility: Eligibility,
        dispatcher: Dispatcher,
        telemetry: TelemetryStore,
        guard_text: Callable[[RunState, str], TaskSpec],
    ) -> None:
        self._config = config
        self._eligibility = eligibility
        self._dispatcher = dispatcher
        self._telemetry = telemetry
        self._guard_text = guard_text

    def review(self, state: RunState, worker: AttemptRecord) -> ReviewVerdict:
        """Review the worker attempt; privacy, budget and the deadline are rechecked per call."""
        worker_agent = worker.decision.agent
        tried: set[Key] = set()
        last = "no eligible different-provider reviewer"
        while True:
            if state.clock.expired():
                return ReviewVerdict("unavailable", "task deadline reached before review")
            prompt = REVIEW_INSTRUCTIONS + state.task.text
            delivery = state.context_flow.spec(prompt) if state.context_flow is not None else None
            spec = self._guard_text(state, prompt)
            verdict = self._eligibility.check(
                spec, state.routing_context(), state.options, state.cap
            )
            usable = [k for k in self._eligibility.usable(verdict) if k not in tried]
            key = pick_reviewer(worker_agent, usable, self._config.routing.lateral)
            if key is None:
                return ReviewVerdict("unavailable", f"{last}; {verdict.stop_reason()}")
            tried.add(key)
            if delivery is not None:
                # Privacy scans the full guard text above; send only task + pointer.
                spec = delivery
            outcome = self._round(state, worker, spec, key, [*verdict.allowed])
            if outcome.kind != "unavailable":
                return outcome
            last = outcome.reason

    def _round(
        self,
        state: RunState,
        worker: AttemptRecord,
        spec: TaskSpec,
        key: Key,
        candidates: list[AgentName],
    ) -> ReviewVerdict:
        agent, tier = key
        decision = RoutingDecision(
            task_id=state.task.id,
            layer="policy",
            agent=agent,
            tier=tier,
            readonly=True,
            candidates=candidates,
            reasons=[
                f"independent review of attempt {worker.n} by a provider other than "
                f"{worker.decision.agent}"
            ],
            classifier=worker.decision.classifier,
            estimated_cost_usd=self._dispatcher.estimate(state, agent),
        )
        self._telemetry.record_decision(decision)
        try:
            before = state.fingerprint(min(_FINGERPRINT_S, state.clock.remaining()))
        except FingerprintError as exc:
            return ReviewVerdict("unavailable", f"cannot verify the diff is intact: {exc}")
        outcome = self._dispatcher.call(
            state, spec=spec, decision=decision, key=key, role="review", readonly=True
        )
        if outcome.attempt is None:
            if outcome.code == "budget":
                self._eligibility.budget_denied.add(agent)
            return ReviewVerdict("unavailable", outcome.reason)
        attempt = outcome.attempt
        try:
            after = state.fingerprint(min(_FINGERPRINT_S, max(state.clock.remaining(), 1.0)))
        except FingerprintError as exc:
            return ReviewVerdict(
                "mutated", f"cannot confirm the reviewer left the diff intact: {exc}"
            )
        verdict = self._judge(attempt, mutated=before != after)
        passed = verdict.kind == "approved"
        state.log_attempt(
            attempt.model_copy(
                update={"review_passed": passed if verdict.kind != "unavailable" else None}
            )
        )
        return verdict

    @staticmethod
    def _judge(attempt: AttemptRecord, *, mutated: bool) -> ReviewVerdict:
        result = attempt.result
        agent = attempt.decision.agent
        if mutated or result.error_kind == "tool_denied":
            return ReviewVerdict(
                "mutated", f"{agent} changed or tried to change the worktree during review"
            )
        if result.error_kind in PROVIDER_ERRORS or result.error_kind == "schema":
            return ReviewVerdict("unavailable", f"{agent} review failed ({result.error_kind})")
        if not result.ok or result.worker_status != "done":
            status = result.worker_status or "unknown"
            return ReviewVerdict(
                "unavailable", f"{agent} review was inconclusive (status {status})"
            )
        blocking = blocking_findings(result.followups)
        if blocking:
            return ReviewVerdict(
                "blocking",
                f"{agent} reported blocking findings",
                clip_words(" ".join(blocking), 120),
            )
        return ReviewVerdict("approved", f"approved by {agent}")
