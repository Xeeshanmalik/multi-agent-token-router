"""Small value types shared by the Director's private orchestration helpers."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from agentstack.cancellation import check_cancelled
from agentstack.contracts import AgentName, AttemptRole

Key = tuple[AgentName, int]
"""An adapter key: provider and tier, exactly as the injected adapters mapping is keyed."""

ChoiceKey = tuple[AgentName, int, AttemptRole]
"""A visited provider/tier/role choice, used to stop retry loops."""

PROVIDER_ERRORS = frozenset({"auth", "rate_limit", "timeout", "crash"})
"""Error kinds that blame the provider, not the work: they try a lateral choice first."""


@dataclass(frozen=True)
class Clock:
    """One absolute monotonic deadline plus the injected wall clock."""

    monotonic: Callable[[], float]
    now: Callable[[], datetime]
    deadline: float

    def remaining(self) -> float:
        """Seconds left before the deadline (zero or negative once it has passed)."""
        check_cancelled()
        return self.deadline - self.monotonic()

    def expired(self) -> bool:
        """True once no further call may be reserved or dispatched."""
        return self.remaining() <= 0
