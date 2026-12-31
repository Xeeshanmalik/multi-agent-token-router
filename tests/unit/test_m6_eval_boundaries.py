"""Active request cancellation and conservative execution usage boundaries."""

from collections.abc import Callable

import pytest

from agentstack.cancellation import CancelToken, RequestCancelledError, cancellation_scope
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


class _Batch:
    def __init__(self) -> None:
        self.requests: list[GoldenExecutionRequest] = []
        self.cases: list[GoldenCaseResult] = []
        self.runs: list[GoldenRunRecord] = []
        self.approvals: list[str] = []
        self.receipts: list[GoldenExecutionResult] = [_confirmed(), _confirmed()]
        self.token: CancelToken | None = None

    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult:
        self.requests.append(request)
        if self.token is not None:
            self.token.cancel()
        return self.receipts[len(self.requests) - 1]

    def approve(self, command: str) -> bool:
        self.approvals.append(command)
        return True

    def run(
        self,
        *,
        approve: Callable[[str], bool] | None = None,
        record_run: Callable[[GoldenRunRecord], None] | None = None,
    ) -> GoldenEvaluationReport:
        return GoldenRunner(repo_hash="a" * 64, evidence="fake").run(
            GoldenSet(
                cases=tuple(
                    GoldenCase(
                        id=f"case-{index}",
                        task="Bounded fake task",
                        repo_ref="b" * 40,
                        verify=f"verify-{index}",
                        cheapest_tier=1,
                    )
                    for index in range(len(self.receipts))
                ),
                manifest_digest="c" * 64,
            ),
            run_id="boundary-run",
            execute=self,
            approve_verify=approve or self.approve,
            record_run=record_run or self.runs.append,
            record_case=self.cases.append,
        )


def _confirmed() -> GoldenExecutionResult:
    return GoldenExecutionResult(
        evidence="fake",
        status="passed",
        executed=True,
        verified_pass=True,
        tokens_in=2,
        tokens_out=3,
    )


def test_token_cancelled_by_noncooperative_executor_stops_next_case() -> None:
    batch = _Batch()
    token = CancelToken()
    batch.token = token
    with cancellation_scope(token), pytest.raises(RequestCancelledError):
        batch.run()
    assert len(batch.requests) == 1
    assert len(batch.cases) == 1
    assert batch.cases[0].verified_pass is True
    assert [run.status for run in batch.runs] == ["running", "cancelled"]


def test_token_cancelled_before_approval_prevents_approval_and_execution() -> None:
    batch = _Batch()
    token = CancelToken()

    def record_run(run: GoldenRunRecord) -> None:
        batch.runs.append(run)
        if run.status == "running":
            token.cancel()

    with cancellation_scope(token), pytest.raises(RequestCancelledError):
        batch.run(record_run=record_run)
    assert not batch.approvals
    assert not batch.requests
    assert batch.runs[-1].status == "cancelled"


def test_token_cancelled_by_approval_stops_remaining_approvals() -> None:
    batch = _Batch()
    token = CancelToken()

    def approve(command: str) -> bool:
        batch.approvals.append(command)
        token.cancel()
        return True

    with cancellation_scope(token), pytest.raises(RequestCancelledError):
        batch.run(approve=approve)
    assert batch.approvals == ["verify-0"]
    assert not batch.requests
    assert batch.runs[-1].status == "cancelled"


@pytest.mark.parametrize("tokens", [None, 999])
def test_tokens_exclude_known_undispatched_receipts(tokens: int | None) -> None:
    batch = _Batch()
    batch.receipts[1] = GoldenExecutionResult(
        evidence="fake", status="skipped", tokens_in=tokens, tokens_out=tokens
    )
    report = batch.run()
    assert report.tokens_in == 2
    assert report.tokens_out == 3


@pytest.mark.parametrize("error_code", ["execution_error", "cancelled"])
def test_tokens_remain_unknown_after_unconfirmed_execution(error_code: str) -> None:
    batch = _Batch()
    batch.receipts[1] = GoldenExecutionResult.model_validate(
        {
            "evidence": "fake",
            "status": "error" if error_code == "execution_error" else "cancelled",
            "has_unknown_cost": True,
            "error_code": error_code,
            "tokens_in": 0,
            "tokens_out": 0,
        }
    )
    report = batch.run()
    assert report.tokens_in is None
    assert report.tokens_out is None


def test_unknown_cost_keeps_confirmed_observed_tokens() -> None:
    batch = _Batch()
    batch.receipts[1] = _confirmed().model_copy(update={"has_unknown_cost": True})
    report = batch.run()
    assert report.has_unknown_cost
    assert report.tokens_in == 4
    assert report.tokens_out == 6
