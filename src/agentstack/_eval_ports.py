"""M6 injected evaluation boundary. Public imports use contracts."""

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from agentstack._eval_models import (
    GoldenCaseResult,
    GoldenEvaluationReport,
    GoldenExecutionRequest,
    GoldenExecutionResult,
    GoldenRunRecord,
    GoldenSet,
)


@runtime_checkable
class GoldenExecutor(Protocol):
    """Coordinator owns worktree/runtime/consent cleanup behind this boundary."""

    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult:
        """Execute only a case belonging to this explicitly approved batch."""
        ...


@runtime_checkable
class GoldenEvaluationService(Protocol):
    """Injected bounded runner; constructing it never probes tools or models."""

    def run(
        self,
        suite: GoldenSet,
        *,
        run_id: str,
        execute: GoldenExecutor,
        approve_verify: Callable[[str], bool],
        record_run: Callable[[GoldenRunRecord], None],
        record_case: Callable[[GoldenCaseResult], None],
    ) -> GoldenEvaluationReport:
        """Approve verification before execution and retain truthful partial receipts."""
        ...
