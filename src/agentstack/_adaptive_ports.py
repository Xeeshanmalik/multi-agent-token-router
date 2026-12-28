"""M6 adaptive ports. Public imports use agentstack.contracts."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from agentstack._adaptive_models import (
    AdaptiveMetricsReport,
    AdaptiveObservation,
    BanditCell,
    LearningOutcome,
    MetaChoice,
    MetaRequest,
)
from agentstack._context_models import EvidenceKind
from agentstack._eval_models import GoldenCaseResult, GoldenRunRecord


@runtime_checkable
class BanditStore(Protocol):
    """Idempotent, provenance-aware outcome storage and nonwriting cell reads."""

    def cells(
        self, task_type: str, complexity: int, *, evidence: EvidenceKind = "live"
    ) -> Sequence[BanditCell]:
        """Read labeled cell observations from exactly one provenance partition."""
        ...

    def record(self, outcome: LearningOutcome) -> None:
        """Record once, refusing conflicting observations for the same task."""
        ...


@runtime_checkable
class MetaRoutingService(Protocol):
    """Pure guarded-candidate selection; never dispatches or grants permission."""

    def choose(self, request: MetaRequest) -> MetaChoice:
        """Return an eligible proposal or a labeled baseline fallback."""
        ...


@runtime_checkable
class AdaptiveMetricsStore(Protocol):
    """Metadata-only recording and read-only, evidence-separated reporting."""

    def record_decision(self, observation: AdaptiveObservation) -> None:
        """Record the initial decision once, refusing conflicts."""
        ...

    def record_run(self, run: GoldenRunRecord) -> None:
        """Insert or advance running to one terminal status, preserving immutable identity."""
        ...

    def record_case(self, case: GoldenCaseResult) -> None:
        """Record an idempotent case receipt for an existing run."""
        ...

    def snapshot(self, since: str = "7d") -> AdaptiveMetricsReport:
        """Read bounded observations without modifying or migrating the source."""
        ...
