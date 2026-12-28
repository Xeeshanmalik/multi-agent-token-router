"""Ten fake cases exercise loader, injected orchestration and metadata rendering."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agentstack.contracts import (
    GoldenCaseResult,
    GoldenExecutionRequest,
    GoldenExecutionResult,
    GoldenRunRecord,
)
from agentstack.eval.golden import load_golden
from agentstack.eval.render import render_eval
from agentstack.eval.runner import GoldenRunner


class _FakeExecutor:
    def __init__(self, receipts: list[GoldenExecutionResult]) -> None:
        self.receipts = receipts
        self.requests: list[GoldenExecutionRequest] = []

    def execute(self, request: GoldenExecutionRequest) -> GoldenExecutionResult:
        self.requests.append(request)
        return self.receipts[len(self.requests) - 1]


def test_ten_fake_cases_preserve_mixed_outcomes_and_unknown_usage(tmp_path: Path) -> None:
    labels = [0, 1, 1, 1, 2, 2, 1, 0, 2, 3]
    initial = [0, 1, 2, 0, 1, 3, None, 3, 2, 3]
    verified = [True, True, False, False, True, None, False, None, True, False]
    statuses = [
        "passed",
        "passed",
        "failed",
        "failed",
        "passed",
        "passed",
        "failed",
        "skipped",
        "passed",
        "failed",
    ]
    costs = [0.0, 0.1, 0.2, 0.0, 0.0, 0.3, 0.4, 0.0, 0.5, 0.6]
    path = tmp_path / "golden.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "cases": [
                    {
                        "id": f"case-{index}",
                        "task": "PRIVATE task instructions",
                        "repo_ref": "a" * 40,
                        "verify": f"PRIVATE verify command-{index % 2}",
                        "cheapest_tier": labels[index],
                        "readonly": index % 2 == 0,
                    }
                    for index in range(10)
                ],
            }
        )
    )
    suite = load_golden(path)
    executor = _FakeExecutor(
        [
            GoldenExecutionResult.model_validate(
                {
                    "task_id": f"task-{index}",
                    "evidence": "fake",
                    "status": statuses[index],
                    "executed": index != 7,
                    "initial_tier": initial[index],
                    "final_tier": initial[index],
                    "verified_pass": verified[index],
                    "known_cost_usd": costs[index],
                    "has_unknown_cost": index in (3, 4),
                    "tokens_in": None if index == 3 else (index + 1) * 10,
                    "tokens_out": None if index == 4 else index + 1,
                    "duration_s": 0.1,
                }
            )
            for index in range(10)
        ]
    )
    runs: list[GoldenRunRecord] = []
    cases: list[GoldenCaseResult] = []
    approvals: list[str] = []

    def approve(command: str) -> bool:
        assert not executor.requests
        approvals.append(command)
        return True

    def record_run(run: GoldenRunRecord) -> None:
        if runs:
            assert runs[-1].status == "running"
            assert run.model_dump(exclude={"status"}) == runs[-1].model_dump(exclude={"status"})
        runs.append(run)

    def record_case(case: GoldenCaseResult) -> None:
        assert runs
        assert runs[-1].status == "running"
        assert case.run_id == runs[-1].run_id
        cases.append(case)

    report = GoldenRunner(
        repo_hash="b" * 64, evidence="fake", now=lambda: datetime(2026, 12, 28, tzinfo=UTC)
    ).run(
        suite,
        run_id="ten-fake-cases",
        execute=executor,
        approve_verify=approve,
        record_run=record_run,
        record_case=record_case,
    )
    assert len(executor.requests) == 10
    assert len(approvals) == 2
    assert [record.status for record in runs] == ["running", "completed"]
    assert report.cases == tuple(cases)
    assert report.executed_count == 9
    assert report.passed_count == 4
    assert report.pass_rate == 0.5  # 4/8 observed verification outcomes.
    assert report.routing_accuracy == 0.5  # 4/8 executed known initial routes.
    assert report.over_routing_rate == 0.25
    assert report.under_routing_rate == 0.25
    assert report.known_spend_usd == pytest.approx(2.1)
    assert report.has_unknown_cost
    assert report.tokens_in is None
    assert report.tokens_out is None
    assert "PRIVATE" not in report.model_dump_json()
    rendered = render_eval(report)
    assert "PRIVATE" not in rendered
    assert "evidence: fake" in rendered
    assert "verified outcomes: 8; unknown: 1" in rendered
    assert "comparable executed cases: 8; excluded: 2" in rendered
    assert "unknown cost components: yes" in rendered
    assert sorted(item.name for item in tmp_path.iterdir()) == ["golden.yaml"]
