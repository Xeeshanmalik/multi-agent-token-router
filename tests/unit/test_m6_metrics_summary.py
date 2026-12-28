"""Synthetic aggregates keep denominators, estimates and evidence explicit."""

from datetime import UTC, datetime

import pytest

from agentstack.contracts import AdaptiveObservation, GoldenCaseResult, GoldenRunRecord
from agentstack.reporting.adaptive import summarize_adaptive
from agentstack.reporting.adaptive_render import render_adaptive

NOW = datetime(2026, 12, 28, tzinfo=UTC)


def decision(task_id: str = "task", **changes: object) -> AdaptiveObservation:
    """Build one bounded metadata observation."""
    values: dict[str, object] = {
        "task_id": task_id,
        "created_at": NOW,
        "evidence": "fake",
        "baseline_agent": "local",
        "baseline_tier": 1,
        "proposed_agent": "local",
        "proposed_tier": 1,
        "eligible": True,
        "shadow": True,
        "applied": False,
        "explored": False,
        "routing_duration_s": 0.01,
    }
    return AdaptiveObservation.model_validate(values | changes)


def run(run_id: str = "run", **changes: object) -> GoldenRunRecord:
    """Build one partial synthetic evaluation run."""
    values: dict[str, object] = {
        "run_id": run_id,
        "created_at": NOW,
        "evidence": "fake",
        "manifest_digest": "a" * 64,
        "repo_hash": "b" * 64,
        "status": "running",
        "total_cases": 10,
    }
    return GoldenRunRecord.model_validate(values | changes)


def case(case_id: str = "case", **changes: object) -> GoldenCaseResult:
    """Build an executed receipt with known observed metadata."""
    values: dict[str, object] = {
        "run_id": "run",
        "case_id": case_id,
        "evidence": "fake",
        "status": "passed",
        "executed": True,
        "initial_tier": 1,
        "cheapest_tier": 1,
        "verified_pass": True,
        "known_cost_usd": 0.0,
        "tokens_in": 0,
        "tokens_out": 0,
    }
    return GoldenCaseResult.model_validate(values | changes)


def test_empty_population_has_no_invented_percentages() -> None:
    report = summarize_adaptive([], [], [])
    assert report.groups == ()
    assert "No adaptive/evaluation observations" in render_adaptive(report)


def test_empty_run_has_unknown_denominators_and_tokens() -> None:
    group = summarize_adaptive([], [run()], []).groups[0]
    assert group.agreement_rate is group.routing_accuracy is group.pass_rate is None
    assert group.tokens_in is group.tokens_out is None
    assert group.run_count == 1
    assert group.case_count == 0


def test_agreement_compares_initial_agent_and_tier_with_eligible_denominator() -> None:
    records = [
        decision("agree"),
        decision("agent", proposed_agent="codex"),
        decision("tier", proposed_tier=2),
        decision("disabled", eligible=False),
        decision("cold", eligible=False),
        decision("fallback", eligible=False),
    ]
    group = summarize_adaptive(records, [], []).groups[0]
    assert (group.decision_count, group.eligible_count, group.comparison_count) == (6, 3, 3)
    assert (group.agreement_count, group.excluded_count, group.agreement_rate) == (1, 3, 1 / 3)


def test_ineligible_predictions_never_supply_cost_estimates() -> None:
    group = summarize_adaptive(
        [decision(eligible=False, estimated_baseline_cost_usd=10.0, estimated_shadow_cost_usd=0.0)],
        [],
        [],
    ).groups[0]
    assert group.estimated_cost_comparable_count == 0
    assert group.estimated_cost_delta_usd is None


def test_counterfactual_estimates_retain_negative_delta_and_ignore_missing_pairs() -> None:
    group = summarize_adaptive(
        [
            decision("pair", estimated_baseline_cost_usd=0.1, estimated_shadow_cost_usd=0.4),
            decision("missing", estimated_baseline_cost_usd=100.0),
        ],
        [],
        [],
    ).groups[0]
    assert group.estimated_cost_comparable_count == 1
    assert group.estimated_baseline_cost_usd == 0.1
    assert group.estimated_shadow_cost_usd == 0.4
    assert group.estimated_cost_delta_usd == pytest.approx(-0.3)


def test_latency_uses_documented_nearest_rank_rule() -> None:
    group = summarize_adaptive(
        [decision(str(index), routing_duration_s=float(index)) for index in range(1, 21)], [], []
    ).groups[0]
    assert group.routing_latency_count == 20
    assert (group.routing_latency_p50_s, group.routing_latency_p95_s) == (10.0, 19.0)


def test_evidence_groups_never_share_comparisons_costs_or_cases() -> None:
    report = summarize_adaptive(
        [decision("live", evidence="live", proposed_agent="codex"), decision()],
        [run("unverified", evidence="unverified")],
        [case(run_id="unverified", evidence="unverified", known_cost_usd=2.0)],
    )
    fake, live, unverified = report.groups
    assert (fake.evidence, live.evidence, unverified.evidence) == ("fake", "live", "unverified")
    assert fake.agreement_rate == 1.0
    assert live.agreement_rate == 0.0
    assert unverified.comparison_count == 0
    assert unverified.known_spend_usd == 2.0
    assert fake.case_count == live.case_count == 0


def test_failed_executions_count_for_route_accuracy_but_skipped_and_unknown_do_not() -> None:
    receipts = [
        case("exact"),
        case("over", status="failed", verified_pass=False, initial_tier=2),
        case("under", status="failed", verified_pass=False, initial_tier=0),
        case("unknown", initial_tier=None),
        case("skipped", status="skipped", executed=False, verified_pass=None),
        case("refused", status="refused", executed=False, verified_pass=None),
    ]
    group = summarize_adaptive([], [run()], receipts).groups[0]
    assert (group.case_count, group.executed_count, group.routed_count) == (6, 4, 3)
    assert (group.routing_correct_count, group.over_routed_count, group.under_routed_count) == (
        1,
        1,
        1,
    )
    assert group.routing_accuracy == group.over_routing_rate == group.under_routing_rate == 1 / 3


def test_unknown_verification_stays_out_of_pass_denominator() -> None:
    group = summarize_adaptive(
        [],
        [run()],
        [
            case("passed"),
            case("failed", status="failed", verified_pass=False),
            case("unknown", status="error", verified_pass=None),
        ],
    ).groups[0]
    assert (group.executed_count, group.verified_count, group.passed_count) == (3, 2, 1)
    assert group.pass_rate == 0.5


def test_known_spend_survives_unknown_cost_and_token_directions_are_independent() -> None:
    group = summarize_adaptive(
        [],
        [run()],
        [
            case("one", known_cost_usd=1.5, tokens_in=10, tokens_out=3),
            case("two", has_unknown_cost=True, tokens_in=None, tokens_out=7),
        ],
    ).groups[0]
    assert group.known_spend_usd == 1.5
    assert group.has_unknown_cost
    assert group.tokens_in is None
    assert group.tokens_out == 10


def test_zero_spend_and_tokens_are_known_values() -> None:
    group = summarize_adaptive([], [run()], [case()]).groups[0]
    assert group.known_spend_usd == 0.0
    assert not group.has_unknown_cost
    assert group.tokens_in == group.tokens_out == 0


@pytest.mark.parametrize("error_code", ["execution_error", "cancelled"])
def test_unconfirmed_execution_keeps_mixed_receipt_token_totals_unknown(error_code: str) -> None:
    group = summarize_adaptive(
        [],
        [run()],
        [
            case("known", tokens_in=10, tokens_out=3),
            case(
                "unconfirmed",
                status="error" if error_code == "execution_error" else "cancelled",
                executed=False,
                verified_pass=None,
                has_unknown_cost=True,
                error_code=error_code,
            ),
        ],
    ).groups[0]
    assert group.executed_count == 1
    assert group.tokens_in is None
    assert group.tokens_out is None
    assert group.has_unknown_cost


def test_duplicate_identical_metadata_does_not_double_count() -> None:
    group = summarize_adaptive([decision()] * 2, [run()] * 2, [case()] * 2).groups[0]
    assert group.decision_count == group.run_count == group.case_count == 1


def test_conflicting_same_identity_is_refused() -> None:
    with pytest.raises(ValueError, match="Conflicting"):
        summarize_adaptive([decision(), decision(proposed_tier=2)], [], [])


@pytest.mark.parametrize("parent", [[], [run(evidence="live")], [run(total_cases=1)]])
def test_orphan_cross_evidence_and_excess_cases_are_refused(parent: list[GoldenRunRecord]) -> None:
    with pytest.raises(ValueError, match="Golden case"):
        summarize_adaptive([], parent, [case("one"), case("two")])


def test_oversized_population_is_refused_instead_of_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agentstack.reporting.adaptive.MAX_ROWS", 1)
    with pytest.raises(ValueError, match="population"):
        summarize_adaptive([decision("one"), decision("two")], [], [])


def test_bypassed_model_validation_is_refused() -> None:
    malformed = decision().model_copy(update={"routing_duration_s": -1.0})
    with pytest.raises(ValueError, match="Invalid adaptive"):
        summarize_adaptive([malformed], [], [])


def test_renderer_labels_estimates_quantiles_denominators_and_unknowns() -> None:
    rendered = render_adaptive(
        summarize_adaptive(
            [decision(estimated_baseline_cost_usd=0.0, estimated_shadow_cost_usd=1.0)],
            [run()],
            [case(has_unknown_cost=True, tokens_in=None)],
        )
    )
    assert "Evidence: fake" in rendered
    assert "(1/1 comparable)" in rendered
    assert "baseline minus proposed USD -1" in rendered
    assert "nearest-rank quantiles" in rendered
    assert "unknown cost present: yes" in rendered
    assert "input unavailable" in rendered
    assert "not measured savings" in rendered


def test_metadata_export_omits_all_source_identifiers_and_text() -> None:
    private_id = "private-task-and-path"
    report = summarize_adaptive([decision(private_id)], [run()], [case(task_id=private_id)])
    exported = report.model_dump_json() + render_adaptive(report)
    assert private_id not in exported
    assert "manifest_digest" not in exported
    assert "repo_hash" not in exported
    assert "task_id" not in exported
