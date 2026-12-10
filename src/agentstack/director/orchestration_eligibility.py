"""Per-run eligibility: availability, budget preview and the privacy guard, intersected.

Privacy only ever narrows: an agent the guard refused once stays refused for the rest of the
task, so a local failure or new failure notes can never widen a lock.
"""

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field

from agentstack.contracts import (
    AGENT_NAMES,
    Adapter,
    AgentName,
    BudgetService,
    RouteHint,
    RoutingContext,
    RoutingService,
    RunOptions,
    TaskSpec,
)
from agentstack.director.orchestration_types import Clock, Key

_REASON_CHARS = 300


@dataclass(frozen=True)
class Verdict:
    """The agents that may run right now, and why the others may not."""

    allowed: list[AgentName]
    hint: RouteHint | None = None
    available: list[AgentName] = field(default_factory=list)
    budget_blocked: dict[AgentName, str] = field(default_factory=dict)
    privacy_denied: frozenset[AgentName] = frozenset()
    privacy_reasons: list[str] = field(default_factory=list)

    def stop_reason(self) -> str:
        """A machine-prefixed explanation of why no further agent is eligible."""
        left = [a for a in self.available if a not in self.privacy_denied]
        budget = "; ".join(f"{a}: {r}" for a, r in self.budget_blocked.items())
        if left and all(a in self.budget_blocked for a in left):
            return _clip(f"budget_exhausted: {budget}")
        if self.privacy_denied:
            why = "; ".join(self.privacy_reasons) or "privacy policy"
            return _clip(f"privacy_locked: cloud agents are not permitted ({why})")
        if self.budget_blocked:
            return _clip(f"budget_exhausted: {budget}")
        return "no_eligible_agent: no available adapter is left to try"


def _clip(text: str) -> str:
    return text if len(text) <= _REASON_CHARS else text[: _REASON_CHARS - 1] + "…"


def estimates_for(options: RunOptions) -> dict[AgentName, float | None]:
    """Local work is free; a cloud price is known only from a coordinator-approved cap."""
    return {
        agent: 0.0 if agent == "local" else options.approved_cloud_caps.get(agent)
        for agent in AGENT_NAMES
    }


class Eligibility:
    """Availability is probed once per key per run; budget and privacy are rechecked per call."""

    def __init__(
        self,
        *,
        router: RoutingService,
        budget: BudgetService,
        adapters: Mapping[Key, Adapter],
        clock: Clock,
    ) -> None:
        self._router = router
        self._budget = budget
        self._adapters = adapters
        self._clock = clock
        self._probed: dict[Key, bool] = {}
        self.privacy_denied: set[AgentName] = set()
        self.budget_denied: set[AgentName] = set()

    def available_keys(self) -> list[Key]:
        """Adapter keys whose adapter reports itself available (a failing probe counts as no)."""
        for key, adapter in self._adapters.items():
            if key not in self._probed:
                self._probed[key] = self._probe(adapter)
        return sorted((k for k, ok in self._probed.items() if ok), key=lambda k: (k[1], k[0]))

    def _probe(self, adapter: Adapter) -> bool:
        """Bound the caller's wait for read-only availability by the whole-task deadline.

        Native probes already have fixed I/O timeouts. If one outlives the task, its daemon
        reader finishes independently; it can never authorize or dispatch a model call.
        No later key is probed after expiry, and a timed-out key is cached unavailable.
        """
        if self._clock.expired():
            return False
        done = threading.Event()
        result: list[bool | BaseException] = []

        def read() -> None:
            try:
                result.append(bool(adapter.available()))
            except Exception:
                result.append(False)
            except BaseException as exc:
                result.append(exc)
            finally:
                done.set()

        threading.Thread(target=read, daemon=True).start()
        while not done.wait(max(min(self._clock.remaining(), 0.01), 0)):
            if self._clock.expired():
                return False
        value = result[0]
        if isinstance(value, BaseException):
            raise value
        return value and not self._clock.expired()

    def check(
        self, guard_task: TaskSpec, context: RoutingContext, options: RunOptions, cap: float
    ) -> Verdict:
        """Intersect availability, a budget preview and the guard for `guard_task`."""
        available = sorted({k[0] for k in self.available_keys()}, key=AGENT_NAMES.index)
        if self._clock.expired():
            return Verdict(allowed=[], available=available)
        snapshot = self._budget.preview(guard_task.id, estimates_for(options), cap)
        blocked = {
            agent: snapshot.reasons.get(agent, "not admitted by the budget guard")
            for agent in available
            if agent not in snapshot.allowed or agent in self.budget_denied
        }
        candidates = [a for a in available if a not in blocked and a not in self.privacy_denied]
        hint: RouteHint | None = None
        allowed: list[AgentName] = []
        reasons: list[str] = []
        if candidates:
            hint = self._router.guard(guard_task, context, options, candidates)
            allowed = [a for a in candidates if a in hint.allowed]
            self.privacy_denied |= set(candidates) - set(allowed)
            reasons = list(hint.reasons)
        return Verdict(
            allowed=allowed,
            hint=hint,
            available=available,
            budget_blocked=blocked,
            privacy_denied=frozenset(self.privacy_denied),
            privacy_reasons=reasons,
        )

    def usable(self, verdict: Verdict) -> list[Key]:
        """Available adapter keys whose agent the verdict allows."""
        return [k for k in self.available_keys() if k[0] in verdict.allowed]
