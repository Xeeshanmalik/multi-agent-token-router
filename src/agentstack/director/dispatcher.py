"""One guarded adapter call: consent, reservation, dispatch and settlement on every path."""

import contextlib
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentstack.config import Config
from agentstack.contracts import (
    Adapter,
    AgentName,
    AgentResult,
    AttemptRecord,
    AttemptRole,
    BudgetDeniedError,
    BudgetService,
    BudgetTicket,
    RoutingDecision,
    TaskSpec,
)
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestration_types import Key

Code = Literal["dispatched", "deadline", "budget", "declined", "no_estimate", "no_adapter"]


@dataclass(frozen=True)
class CallOutcome:
    """The result of trying one call; `attempt` is None when nothing was dispatched."""

    code: Code
    attempt: AttemptRecord | None = None
    reason: str = ""


def _crash_result(exc: Exception) -> AgentResult:
    """A truthful stand-in for an adapter that raised: no cost or session is invented."""
    return AgentResult(
        ok=False,
        summary=f"adapter raised {type(exc).__name__}",
        files_changed=[],
        followups=[],
        session_id=None,
        tokens_in=None,
        tokens_out=None,
        cost_usd=None,
        duration_s=0.0,
        raw_path=Path(os.devnull),
        error_kind="crash",
    )


class Dispatcher:
    """Reserve before every real call and settle it exactly once, however the call ends."""

    def __init__(
        self,
        *,
        config: Config,
        budget: BudgetService,
        adapters: Mapping[Key, Adapter],
        confirm_paid: Callable[[AgentName, float], bool],
    ) -> None:
        self._config = config
        self._budget = budget
        self._adapters = adapters
        self._confirm = confirm_paid

    def estimate(self, state: RunState, agent: AgentName) -> float | None:
        """Free for local; a coordinator-approved cap for cloud; None when no price is known."""
        return 0.0 if agent == "local" else state.options.approved_cloud_caps.get(agent)

    def call(
        self,
        state: RunState,
        *,
        spec: TaskSpec,
        decision: RoutingDecision,
        key: Key,
        role: AttemptRole,
        readonly: bool,
    ) -> CallOutcome:
        """Run `spec` once on `key`, or report why the call was refused before any spend."""
        agent = key[0]
        adapter = self._adapters.get(key)
        if adapter is None:
            return CallOutcome("no_adapter", reason=f"no adapter for {agent} tier {key[1]}")
        if state.clock.expired():
            return CallOutcome("deadline", reason="task deadline reached")
        estimate = self.estimate(state, agent)
        if estimate is None:
            return CallOutcome("no_estimate", reason=f"no approved cost estimate for {agent}")
        needs_consent = agent != "local" and estimate > self._config.confirm_above_usd
        if needs_consent and not self._confirm(agent, estimate):
            return CallOutcome("declined", reason=f"paid call to {agent} was declined")
        try:
            ticket = self._budget.reserve(
                spec.id, state.next_n, agent, estimate, state.cap, role=role
            )
        except BudgetDeniedError as exc:
            return CallOutcome("budget", reason=str(exc))
        try:
            state.next_n += 1
            expired = state.clock.expired()
            if not expired and state.context_flow is not None:
                state.context_flow.begin_call(agent, role, key[1])
        except BaseException:
            with contextlib.suppress(Exception):
                self._budget.settle(ticket, None, started=False)
            raise
        if expired:
            self._budget.settle(ticket, None, started=False)
            return CallOutcome("deadline", reason="task deadline reached")
        result = self._run(state, adapter, ticket, spec, role, readonly, agent, key[1])
        attempt = AttemptRecord(
            task_id=spec.id,
            n=ticket.n,
            role=role,
            decision=decision,
            result=result,
            created_at=state.clock.now(),
        )
        state.log_attempt(attempt)
        state.remember_session(agent, role, result, key[1])
        if state.context_flow is not None:
            state.context_flow.assert_intact()
            state.context_flow.observe(result)
        return CallOutcome("dispatched", attempt)

    def _run(
        self,
        state: RunState,
        adapter: Adapter,
        ticket: BudgetTicket,
        spec: TaskSpec,
        role: AttemptRole,
        readonly: bool,
        agent: AgentName,
        tier: int,
    ) -> AgentResult:
        try:
            run_spec = TaskSpec(
                id=spec.id,
                text=spec.text,
                brief_path=spec.brief_path,
                max_usd=ticket.reserved_usd or None,
                timeout_s=state.clock.remaining(),
            )
            resume = state.resume_for(agent, role, tier)
        except BaseException:
            with contextlib.suppress(Exception):
                self._budget.settle(ticket, None, started=False)
            raise
        try:
            result = adapter.run(run_spec, state.cwd, readonly, resume)
        except Exception as exc:
            self._budget.settle(ticket, None, started=True)
            state.add_cost(agent, None)
            return _crash_result(exc)
        except BaseException:
            # An interrupt must not be masked: if settling fails, the reservation keeps its
            # liability (it is never auto-cleared) and the interrupt still propagates.
            with contextlib.suppress(Exception):
                self._budget.settle(ticket, None, started=True)
                state.add_cost(agent, None)
            raise
        self._budget.settle(ticket, result, started=True)
        state.add_cost(agent, result)
        return result
