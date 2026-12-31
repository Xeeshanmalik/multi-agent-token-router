"""Injected golden orchestration with approval and metadata-only partial receipts."""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError
from datetime import UTC, datetime
from typing import Literal

from pydantic import TypeAdapter

from agentstack.cancellation import check_cancelled
from agentstack.contracts import (
    Digest,
    EvidenceKind,
    GoldenCase,
    GoldenCaseResult,
    GoldenEvaluationReport,
    GoldenExecutionRequest,
    GoldenExecutionResult,
    GoldenExecutor,
    GoldenRunRecord,
    GoldenSet,
)
from agentstack.eval.validation import validate_suite

_Cancellation = (KeyboardInterrupt, SystemExit, asyncio.CancelledError, CancelledError)
_Terminal = Literal["completed", "cancelled", "failed", "refused"]


def _summary(run: GoldenRunRecord, cases: Sequence[GoldenCaseResult]) -> GoldenEvaluationReport:
    executed = [case for case in cases if case.executed]
    routed = [case for case in executed if case.initial_tier is not None]
    labeled = [case for case in executed if case.verified_pass is not None]
    passed = sum(case.verified_pass is True for case in executed)
    unknown_execution = any(
        not case.executed
        and case.has_unknown_cost
        and (
            case.status in {"error", "cancelled"}
            or case.error_code in {"execution_error", "cancelled"}
        )
        for case in cases
    )
    return GoldenEvaluationReport(
        run=run,
        cases=tuple(cases),
        executed_count=len(executed),
        passed_count=passed,
        known_spend_usd=sum(case.known_cost_usd for case in cases),
        has_unknown_cost=any(case.has_unknown_cost for case in cases),
        tokens_in=(
            sum(case.tokens_in for case in executed if case.tokens_in is not None)
            if executed
            and not unknown_execution
            and all(case.tokens_in is not None for case in executed)
            else None
        ),
        tokens_out=(
            sum(case.tokens_out for case in executed if case.tokens_out is not None)
            if executed
            and not unknown_execution
            and all(case.tokens_out is not None for case in executed)
            else None
        ),
        routing_accuracy=(
            sum(case.initial_tier == case.cheapest_tier for case in routed) / len(routed)
            if routed
            else None
        ),
        over_routing_rate=(
            sum(
                case.initial_tier > case.cheapest_tier
                for case in routed
                if case.initial_tier is not None
            )
            / len(routed)
            if routed
            else None
        ),
        under_routing_rate=(
            sum(
                case.initial_tier < case.cheapest_tier
                for case in routed
                if case.initial_tier is not None
            )
            / len(routed)
            if routed
            else None
        ),
        pass_rate=passed / len(labeled) if labeled else None,
    )


class GoldenRunner:
    """Validate and approve a complete batch before using its injected executor."""

    def __init__(
        self,
        *,
        repo_hash: str,
        evidence: EvidenceKind = "unverified",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo_hash = TypeAdapter(Digest).validate_python(repo_hash, strict=True)
        self._evidence = TypeAdapter(EvidenceKind).validate_python(evidence, strict=True)
        self._now = now or (lambda: datetime.now(UTC))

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
        """Run approved cases, stopping on executor faults and preserving cancellation."""
        suite = validate_suite(suite)
        created_at = self._now()
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("golden clock must be timezone-aware")
        run = GoldenRunRecord(
            run_id=run_id,
            created_at=created_at.astimezone(UTC),
            evidence=self._evidence,
            manifest_digest=suite.manifest_digest,
            repo_hash=self._repo_hash,
            status="running",
            total_cases=len(suite.cases),
        )
        record_run(run)
        cases: list[GoldenCaseResult] = []
        active_case: GoldenCase | None = None
        terminal_started = False

        def finish(status: _Terminal) -> GoldenEvaluationReport:
            nonlocal terminal_started
            terminal = GoldenRunRecord.model_validate(
                {**run.model_dump(), "status": status}, strict=True
            )
            terminal_started = True
            record_run(terminal)
            return _summary(terminal, cases)

        def save(case: GoldenCase, result: GoldenExecutionResult) -> None:
            receipt = GoldenCaseResult(
                **result.model_dump(),
                run_id=run.run_id,
                case_id=case.id,
                cheapest_tier=case.cheapest_tier,
            )
            cases.append(receipt)
            record_case(receipt)

        try:
            check_cancelled()
            for command in dict.fromkeys(case.verify for case in suite.cases):
                check_cancelled()
                approved = approve_verify(command)
                check_cancelled()
                if approved is not True:
                    for case in suite.cases:
                        save(
                            case,
                            GoldenExecutionResult(
                                evidence=self._evidence,
                                status="refused",
                                error_code="verification_declined",
                            ),
                        )
                    return finish("refused")
            for case in suite.cases:
                check_cancelled()
                request = GoldenExecutionRequest(run_id=run_id, case=case)
                check_cancelled()
                active_case = case
                try:
                    result = GoldenExecutionResult.model_validate(
                        execute.execute(request).model_dump(),
                        strict=True,
                    )
                    if result.evidence != self._evidence:
                        raise ValueError("executor evidence disagrees with approved run")
                except _Cancellation:
                    raise
                except Exception:
                    save(
                        case,
                        GoldenExecutionResult(
                            evidence=self._evidence,
                            status="error",
                            has_unknown_cost=True,
                            error_code="execution_error",
                        ),
                    )
                    active_case = None
                    return finish("failed")
                save(case, result)
                active_case = None
                check_cancelled()
                if result.status == "cancelled":
                    return finish("cancelled")
                if result.status == "error":
                    return finish("failed")
                if result.status == "refused":
                    return finish("refused")
            return finish("completed")
        except _Cancellation as cancellation:
            try:
                if active_case is not None and all(
                    case.case_id != active_case.id for case in cases
                ):
                    save(
                        active_case,
                        GoldenExecutionResult(
                            evidence=self._evidence,
                            status="cancelled",
                            has_unknown_cost=True,
                            error_code="cancelled",
                        ),
                    )
            finally:
                try:
                    if not terminal_started:
                        finish("cancelled")
                finally:
                    raise cancellation
        except Exception:
            if not terminal_started:
                finish("failed")
            raise
