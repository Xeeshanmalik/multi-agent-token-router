"""Approval, immutable run identity, fault and cancellation boundaries."""

import asyncio
from collections.abc import Callable
from concurrent.futures import CancelledError
from datetime import UTC, datetime, timedelta, timezone

import pytest

from agentstack.contracts import (
    GoldenCase,
    GoldenCaseResult,
    GoldenEvaluationReport,
    GoldenExecutionRequest,
    GoldenExecutionResult,
    GoldenRunRecord,
    GoldenSet,
)
from agentstack.eval.runner import GoldenRunner

NOW = datetime(2026, 12, 28, tzinfo=UTC)


def _suite() -> GoldenSet:
    return GoldenSet(
        cases=tuple(
            GoldenCase(
                id=f"case-{index}",
                task="Secret task text",
                repo_ref="a" * 40,
                verify=f"verify-{index % 2}",
                cheapest_tier=1,
            )
            for index in range(3)
        ),
        manifest_digest="b" * 64,
    )


class _Executor:
    def __init__(self, call: Callable[[GoldenExecutionRequest], GoldenExecutionResult]) -> None:
        self.requests: list[GoldenExecutionRequest] = []
        self._call = call

    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult:
        self.requests.append(request)
        return self._call(request)


class _Run:
    def __init__(self) -> None:
        self.runs: list[GoldenRunRecord] = []
        self.cases: list[GoldenCaseResult] = []
        self.approved: list[str] = []
        self.executor = _Executor(lambda _: _passed())

    def approve(self, command: str) -> bool:
        self.approved.append(command)
        assert not self.executor.requests
        return True

    def record_run(self, run: GoldenRunRecord) -> None:
        assert run.status == "running" if not self.runs else self.runs[-1].status == "running"
        self.runs.append(run)

    def record_case(self, case: GoldenCaseResult) -> None:
        assert self.runs
        assert self.runs[-1].status == "running"
        self.cases.append(case)

    def run(
        self,
        *,
        approve: Callable[[str], bool] | None = None,
        suite: GoldenSet | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> GoldenEvaluationReport:
        return GoldenRunner(repo_hash="c" * 64, evidence="fake", now=now or (lambda: NOW)).run(
            suite or _suite(),
            run_id="run-1",
            execute=self.executor,
            approve_verify=approve or self.approve,
            record_run=self.record_run,
            record_case=self.record_case,
        )


def _passed() -> GoldenExecutionResult:
    return GoldenExecutionResult(
        evidence="fake",
        status="passed",
        executed=True,
        initial_tier=1,
        final_tier=1,
        verified_pass=True,
        known_cost_usd=0.0,
        tokens_in=0,
        tokens_out=0,
    )


def test_runner_approves_distinct_commands_once_before_execution() -> None:
    run = _Run()
    report = run.run()
    assert run.approved == ["verify-0", "verify-1"]
    assert len(run.executor.requests) == 3
    assert report.executed_count == 3


@pytest.mark.parametrize("response", [False, None, 1, "yes"])
def test_runner_requires_strict_true_approval(response: object) -> None:
    run = _Run()
    # Deliberately adversarial callback, despite its annotated bool return contract.
    report = run.run(approve=lambda _: response)  # type: ignore[arg-type, return-value]
    assert report.run.status == "refused"
    assert not run.executor.requests
    assert len(report.cases) == 3
    assert {case.error_code for case in report.cases} == {"verification_declined"}


def test_runner_later_decline_prevents_all_execution() -> None:
    run = _Run()
    report = run.run(approve=lambda command: command == "verify-0")
    assert not run.executor.requests
    assert report.run.status == "refused"


def test_runner_keeps_identity_fixed_across_running_and_terminal_records() -> None:
    run = _Run()
    report = run.run()
    assert [record.status for record in run.runs] == ["running", "completed"]
    assert run.runs[0].model_dump(exclude={"status"}) == run.runs[1].model_dump(exclude={"status"})
    assert report.run.created_at == NOW
    assert all(case.evidence == "fake" for case in report.cases)


def test_runner_normalizes_aware_clock_to_utc() -> None:
    report = _Run().run(now=lambda: NOW.astimezone(timezone(timedelta(hours=3))))
    assert report.run.created_at.tzinfo == UTC


def test_runner_rejects_naive_clock_before_recording() -> None:
    run = _Run()
    with pytest.raises(ValueError, match="timezone-aware"):
        run.run(now=lambda: datetime(2026, 12, 28))
    assert not run.runs
    assert not run.approved


def test_runner_revalidates_entire_suite_before_approval() -> None:
    run = _Run()
    invalid = _suite().model_copy(update={"cases": ()})
    with pytest.raises(ValueError, match="invalid golden suite"):
        run.run(suite=invalid)
    assert not run.runs
    assert not run.approved
    assert not run.executor.requests


def test_runner_constructor_is_pure_and_defaults_unverified() -> None:
    def clock() -> datetime:
        pytest.fail("construction must not read the clock")

    GoldenRunner(repo_hash="a" * 64, now=clock)


def test_runner_rejects_invalid_repository_digest() -> None:
    with pytest.raises(ValueError, match="String should match"):
        GoldenRunner(repo_hash="main")


def test_runner_executor_exception_stops_and_redacts() -> None:
    run = _Run()

    def crash(_: GoldenExecutionRequest) -> GoldenExecutionResult:
        raise RuntimeError("SECRET /private/repo verification transcript")

    run.executor = _Executor(crash)
    report = run.run()
    assert len(run.executor.requests) == 1
    assert report.run.status == "failed"
    assert report.cases[0].error_code == "execution_error"
    assert report.has_unknown_cost
    assert report.tokens_in is None
    assert "SECRET" not in report.model_dump_json()


def test_runner_evidence_mismatch_never_relabels_receipt() -> None:
    run = _Run()
    run.executor = _Executor(lambda _: _passed().model_copy(update={"evidence": "live"}))
    report = run.run()
    assert len(run.executor.requests) == 1
    assert report.cases[0].status == "error"
    assert report.cases[0].verified_pass is None
    assert report.cases[0].has_unknown_cost
    assert report.run.evidence == "fake"


def test_runner_revalidates_executor_receipt() -> None:
    run = _Run()
    run.executor = _Executor(lambda _: _passed().model_copy(update={"initial_tier": 99}))
    report = run.run()
    assert report.run.status == "failed"
    assert report.cases[0].error_code == "execution_error"


@pytest.mark.parametrize(
    "cancellation", [KeyboardInterrupt, SystemExit, asyncio.CancelledError, CancelledError]
)
def test_runner_cancellation_retains_partial_and_reraises(
    cancellation: type[BaseException],
) -> None:
    run = _Run()

    def cancel(request: GoldenExecutionRequest) -> GoldenExecutionResult:
        if request.case.id == "case-1":
            raise cancellation()
        return _passed()

    run.executor = _Executor(cancel)
    with pytest.raises(cancellation):
        run.run()
    assert len(run.executor.requests) == 2
    assert [case.status for case in run.cases] == ["passed", "cancelled"]
    assert [record.status for record in run.runs] == ["running", "cancelled"]
    assert run.cases[-1].has_unknown_cost


def test_runner_cancelled_approval_has_no_case_or_execution() -> None:
    run = _Run()

    def cancel(_: str) -> bool:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run.run(approve=cancel)
    assert not run.cases
    assert not run.executor.requests
    assert run.runs[-1].status == "cancelled"


@pytest.mark.parametrize("status", ["cancelled", "error", "refused"])
def test_runner_terminal_executor_fault_stops_later_cases(status: str) -> None:
    run = _Run()
    run.executor = _Executor(
        lambda _: GoldenExecutionResult.model_validate({"evidence": "fake", "status": status})
    )
    report = run.run()
    assert len(run.executor.requests) == 1
    assert report.run.status == ("failed" if status == "error" else status)


def test_runner_verification_failure_does_not_abort_remaining_cases() -> None:
    run = _Run()
    run.executor = _Executor(
        lambda _: _passed().model_copy(update={"status": "failed", "verified_pass": False})
    )
    report = run.run()
    assert len(run.executor.requests) == 3
    assert report.run.status == "completed"
    assert report.pass_rate == 0.0


def test_runner_callback_fault_closes_run_and_stops_execution() -> None:
    run = _Run()

    def fail(_: GoldenCaseResult) -> None:
        raise RuntimeError("storage failure")

    run.record_case = fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="storage failure"):
        run.run()
    assert len(run.executor.requests) == 1
    assert [record.status for record in run.runs] == ["running", "failed"]


def test_runner_terminal_callback_fault_never_writes_second_terminal() -> None:
    run = _Run()

    def fail(record: GoldenRunRecord) -> None:
        run.runs.append(record)
        if record.status != "running":
            raise RuntimeError("write uncertain")

    run.record_run = fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="write uncertain"):
        run.run()
    assert [record.status for record in run.runs] == ["running", "completed"]


def test_runner_cancellation_survives_receipt_callback_failure() -> None:
    run = _Run()

    def cancel(_: GoldenExecutionRequest) -> GoldenExecutionResult:
        raise KeyboardInterrupt

    def fail(_: GoldenCaseResult) -> None:
        raise RuntimeError("storage failed")

    run.executor = _Executor(cancel)
    run.record_case = fail  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        run.run()
    assert [record.status for record in run.runs] == ["running", "cancelled"]


def test_runner_callback_cancellation_never_overwrites_observed_receipt() -> None:
    run = _Run()
    attempts: list[GoldenCaseResult] = []

    def cancel(receipt: GoldenCaseResult) -> None:
        attempts.append(receipt)
        raise KeyboardInterrupt

    run.record_case = cancel  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        run.run()
    assert len(attempts) == 1
    assert attempts[0].status == "passed"
    assert run.runs[-1].status == "cancelled"


def test_runner_approval_fault_stops_without_execution() -> None:
    run = _Run()

    def fail(_: str) -> bool:
        raise RuntimeError("approval unavailable")

    with pytest.raises(RuntimeError, match="approval unavailable"):
        run.run(approve=fail)
    assert not run.executor.requests
    assert [record.status for record in run.runs] == ["running", "failed"]


def test_runner_sums_observed_tokens_without_inventing_unknowns() -> None:
    run = _Run()
    run.executor = _Executor(
        lambda _: _passed().model_copy(update={"tokens_in": 2, "tokens_out": 3})
    )
    report = run.run()
    assert report.tokens_in == 6
    assert report.tokens_out == 9


def test_runner_has_no_pass_denominator_without_observed_verification() -> None:
    run = _Run()
    run.executor = _Executor(lambda _: _passed().model_copy(update={"verified_pass": None}))
    report = run.run()
    assert report.executed_count == 3
    assert report.passed_count == 0
    assert report.pass_rate is None


def test_runner_has_no_routing_denominator_for_unknown_initial_tiers() -> None:
    run = _Run()
    run.executor = _Executor(lambda _: _passed().model_copy(update={"initial_tier": None}))
    report = run.run()
    assert report.routing_accuracy is None
    assert report.over_routing_rate is None
    assert report.under_routing_rate is None


def test_runner_default_unverified_evidence_remains_unverified() -> None:
    executor = _Executor(lambda _: GoldenExecutionResult(status="skipped"))
    report = GoldenRunner(repo_hash="c" * 64, now=lambda: NOW).run(
        _suite(),
        run_id="unverified-run",
        execute=executor,
        approve_verify=lambda _: True,
        record_run=lambda _: None,
        record_case=lambda _: None,
    )
    assert report.run.evidence == "unverified"
    assert all(case.evidence == "unverified" for case in report.cases)
