"""Evaluation output distinguishes unobserved values from observed zeros."""

from datetime import UTC, datetime

import pytest

from agentstack.contracts import GoldenEvaluationReport, GoldenRunRecord
from agentstack.eval.render import render_eval


def _report() -> GoldenEvaluationReport:
    return GoldenEvaluationReport(
        run=GoldenRunRecord(
            run_id="safe-run",
            created_at=datetime(2026, 12, 28, tzinfo=UTC),
            evidence="unverified",
            manifest_digest="a" * 64,
            repo_hash="b" * 64,
            status="cancelled",
            total_cases=10,
        )
    )


def test_render_unknown_rates_and_tokens_are_explicit() -> None:
    rendered = render_eval(_report())
    assert "accuracy: unavailable" in rendered
    assert "pass rate: unavailable" in rendered
    assert "tokens in/out: unknown/unknown" in rendered
    assert "evidence: unverified" in rendered
    assert "Cases: 0/10; executed: 0" in rendered


def test_render_known_zero_remains_zero() -> None:
    rendered = render_eval(
        _report().model_copy(
            update={
                "routing_accuracy": 0.0,
                "pass_rate": 0.0,
                "tokens_in": 0,
                "tokens_out": 0,
            }
        )
    )
    assert "accuracy: 0.0%" in rendered
    assert "pass rate: 0.0%" in rendered
    assert "tokens in/out: 0/0" in rendered
    assert "Known spend: $0.000000" in rendered


@pytest.mark.parametrize("evidence", ["fake", "live", "unverified"])
def test_render_always_labels_trusted_evidence(evidence: str) -> None:
    report = _report()
    run = GoldenRunRecord.model_validate({**report.run.model_dump(), "evidence": evidence})
    rendered = render_eval(report.model_copy(update={"run": run}))
    assert f"evidence: {evidence}" in rendered
