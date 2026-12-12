"""M5 frozen surface ports. Public imports use agentstack.contracts."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from agentstack._stats_models import StatsReport
from agentstack._surface_models import (
    ApprovalRequest,
    InitPlan,
    InitResult,
    SurfaceEvent,
    SurfaceRequest,
    SurfaceResponse,
)

SurfaceApproval = Callable[[ApprovalRequest], bool]
SurfaceProgress = Callable[[SurfaceEvent], None]


@runtime_checkable
class Initializer(Protocol):
    """B1: pure plans, guarded writes, no backend activation or command execution."""

    def plan(self, root: Path, *, verify: str | None = None) -> InitPlan:
        """Read a bounded project inventory and prepare only supported generated files."""
        ...

    def apply(self, plan: InitPlan) -> InitResult:
        """Check preconditions and publish safe idempotent generated files."""
        ...


@runtime_checkable
class SurfaceService(Protocol):
    """Coordinator facade enforces runtime admission and surface-specific egress policy."""

    def call(
        self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
    ) -> SurfaceResponse:
        """Execute one bounded request; no request field grants approval."""
        ...


@runtime_checkable
class StatsService(Protocol):
    """B3: existing metadata reads only; never probe agents, migrate DBs or run experiments."""

    def report(self, since: str = "7d") -> StatsReport:
        """Return truthful existing observations, preserving missing-evidence reasons."""
        ...
