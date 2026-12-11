"""TokenComparator: exact paired totals and honest handling of every incomplete observation."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from agentstack.context.measurement import TokenComparator
from agentstack.contracts import (
    ContextMeasurement,
    TokenComparisonReport,
    TokenComparisonService,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
EXECUTION = [
    {"agent": "codex", "role": "worker", "tier": 2, "model_id": "m-1", "cli_version": "1.0"}
]


def usage(inp: int | None, out: int | None, method: str = "reported") -> dict[str, Any]:
    return {"input_tokens": inp, "output_tokens": out, "method": method}


NO_CALLS = usage(0, 0, "no_calls")


def record(mode: str, sample: str = "s1", **changes: Any) -> ContextMeasurement:
    base: dict[str, Any] = {
        "experiment_id": "exp",
        "sample_id": sample,
        "task_id": f"{sample}-{mode}",
        "mode": mode,
        "evidence": "fake",
        "created_at": NOW,
        "repo_hash": "a" * 64,
        "base_commit": "b" * 40,
        "task_hash": "c" * 64,
        "configuration_hash": "d" * 64,
        "execution": EXECUTION,
        "provider_usage": usage(1000, 200),
        "packing_usage": NO_CALLS,
        "completed": True,
        "passed": True,
    }
    return ContextMeasurement.model_validate({**base, **changes})


def pair(sample: str = "s1", **brief_changes: Any) -> list[ContextMeasurement]:
    return [record("baseline", sample), record("brief", sample, **brief_changes)]


def only(records: Sequence[ContextMeasurement]) -> TokenComparisonReport:
    reports = TokenComparator().compare(records)
    assert len(reports) == 1
    return reports[0]


# baseline provider (in, out), brief provider (in, out), brief packing (in, out)
FIVE = {
    "s1": ((1000, 200), (600, 150), (50, 10)),
    "s2": ((2000, 300), (900, 250), (60, 20)),
    "s3": ((500, 50), (700, 80), (40, 5)),  # brief used more
    "s4": ((4000, 400), (1500, 300), (100, 30)),
    "s5": ((800, 90), (400, 60), (0, 0)),
}


def five_pairs() -> list[ContextMeasurement]:
    records = []
    for sample, (before, after, packing) in FIVE.items():
        records.append(record("baseline", sample, provider_usage=usage(*before)))
        records.append(
            record(
                "brief",
                sample,
                provider_usage=usage(*after),
                packing_usage=usage(*packing),
            )
        )
    return records


def test_satisfies_the_comparison_port() -> None:
    assert isinstance(TokenComparator(), TokenComparisonService)


def test_no_records_make_no_report() -> None:
    assert TokenComparator().compare([]) == []


def test_five_pairs_give_exact_totals_including_packing_overhead() -> None:
    report = only(five_pairs())
    assert report.complete is True
    assert [p.baseline_tokens for p in report.pairs] == [1200, 2300, 550, 4400, 890]
    assert [p.brief_tokens for p in report.pairs] == [810, 1230, 825, 1930, 460]
    assert (report.baseline_tokens, report.brief_tokens, report.saved_tokens) == (9340, 5255, 4085)


def test_savings_are_signed_and_never_clipped() -> None:
    report = only(five_pairs())
    assert [p.saved_tokens for p in report.pairs] == [390, 1070, -275, 2470, 430]


def test_fake_evidence_stays_visibly_fake() -> None:
    report = only(five_pairs())
    assert report.evidence == "fake"
    assert any("fake evidence" in w for w in report.warnings)


def test_live_evidence_has_no_evidence_warning() -> None:
    records = [record("baseline", evidence="live"), record("brief", evidence="live")]
    assert only(records).warnings == []


def test_output_is_independent_of_input_order() -> None:
    records = five_pairs()
    assert TokenComparator().compare(records) == TokenComparator().compare(records[::-1])


def test_evidence_kinds_are_never_mixed() -> None:
    reports = TokenComparator().compare([record("baseline"), record("brief", evidence="live")])
    assert [(r.evidence, r.pairs[0].status) for r in reports] == [
        ("fake", "missing_brief"),
        ("live", "missing_baseline"),
    ]


def test_experiments_are_reported_separately_in_sorted_order() -> None:
    records = [record("baseline", experiment_id="zeta"), record("brief", experiment_id="alpha")]
    assert [r.experiment_id for r in TokenComparator().compare(records)] == ["alpha", "zeta"]


@pytest.mark.parametrize(
    ("mode", "status"), [("brief", "missing_baseline"), ("baseline", "missing_brief")]
)
def test_a_missing_side_is_kept_and_named(mode: str, status: str) -> None:
    report = only([record(mode)])
    assert report.pairs[0].status == status
    assert report.pairs[0].saved_tokens is None


@pytest.mark.parametrize("mode", ["baseline", "brief"])
def test_a_duplicated_mode_prefers_no_observation(mode: str) -> None:
    extra = record(mode, task_id="again", provider_usage=usage(1, 1))
    row = only([*pair(), extra]).pairs[0]
    assert row.status == "duplicate"
    assert (row.baseline, row.brief, row.saved_tokens) == (None, None, None)
    assert "2" in row.note


def test_an_identical_repeat_is_still_a_duplicate() -> None:
    assert only([*pair(), record("brief")]).pairs[0].status == "duplicate"


def test_duplicate_outranks_a_missing_side() -> None:
    assert only([record("brief"), record("brief")]).pairs[0].status == "duplicate"


@pytest.mark.parametrize(
    "changes", [{"passed": False}, {"passed": False, "completed": False, "execution": []}]
)
def test_failed_or_cancelled_runs_are_kept_as_failed(changes: dict[str, Any]) -> None:
    row = only(pair(**changes)).pairs[0]
    assert row.status == "failed"
    assert row.brief is not None
    assert row.saved_tokens is None


def test_failure_outranks_provenance_and_usage_problems() -> None:
    row = only(pair(passed=False, task_hash="e" * 64, provider_usage=usage(None, None, "unknown")))
    assert row.pairs[0].status == "failed"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo_hash", "e" * 64),
        ("base_commit", "e" * 40),
        ("task_hash", "e" * 64),
        ("configuration_hash", "e" * 64),
    ],
)
def test_differing_provenance_is_incomparable(field: str, value: str) -> None:
    row = only(pair(**{field: value})).pairs[0]
    assert row.status == "provenance_mismatch"
    assert field in row.note


@pytest.mark.parametrize(
    "change",
    [
        {"agent": "claude"},
        {"tier": 3},
        {"role": "review"},
        {"model_id": "m-2"},
        {"cli_version": "2.0"},
    ],
)
def test_a_changed_execution_is_not_credited_to_briefs(change: dict[str, Any]) -> None:
    row = only(pair(execution=[{**EXECUTION[0], **change}])).pairs[0]
    assert row.status == "provenance_mismatch"


def test_an_extra_attempt_changes_the_execution_sequence() -> None:
    assert only(pair(execution=EXECUTION * 2)).pairs[0].status == "provenance_mismatch"


@pytest.mark.parametrize("field", ["model_id", "cli_version"])
@pytest.mark.parametrize("value", [None, "unknown", "default", "same", "  ", "Latest"])
def test_unresolved_identities_are_incomparable_even_when_equal(
    field: str, value: str | None
) -> None:
    execution = [{**EXECUTION[0], field: value}]
    records = [
        record("baseline", execution=execution),
        record("brief", execution=execution),
    ]
    assert only(records).pairs[0].status == "provenance_mismatch"


def test_provenance_outranks_unknown_usage() -> None:
    row = only(pair(task_hash="e" * 64, provider_usage=usage(None, None, "unknown"))).pairs[0]
    assert row.status == "provenance_mismatch"


@pytest.mark.parametrize(
    "bad",
    [
        usage(None, None, "unknown"),
        usage(10, None),
        usage(None, 10),
        usage(10, 10, "estimate"),
        usage(10, 10, "tokenizer"),
        NO_CALLS,
    ],
)
def test_unmeasured_provider_usage_claims_no_savings(bad: dict[str, Any]) -> None:
    row = only(pair(provider_usage=bad)).pairs[0]
    assert row.status == "unknown_usage"
    assert (row.brief_tokens, row.saved_tokens) == (None, None)


@pytest.mark.parametrize(
    "bad",
    [usage(None, None, "unknown"), usage(5, None), usage(5, 5, "estimate")],
)
def test_unknown_packing_overhead_is_not_treated_as_zero(bad: dict[str, Any]) -> None:
    assert only(pair(packing_usage=bad)).pairs[0].status == "unknown_usage"


def test_one_incomparable_pair_removes_every_aggregate() -> None:
    report = only([*five_pairs(), record("baseline", "s6")])
    assert report.complete is False
    assert (report.baseline_tokens, report.brief_tokens, report.saved_tokens) == (None, None, None)
    assert len(report.pairs) == 6
    assert any("1 of 6" in w and "missing_brief" in w for w in report.warnings)


def test_a_malformed_record_raises_instead_of_vanishing() -> None:
    broken = record("brief").model_copy(update={"mode": "neither"})
    with pytest.raises(ValidationError):
        TokenComparator().compare([record("baseline"), broken])


def test_measurements_have_nowhere_to_put_text_or_session_ids() -> None:
    for extra in ("prompt", "transcript", "session_id", "brief_text"):
        with pytest.raises(ValidationError):
            record("brief", **{extra: "sk-secret"})


def test_notes_and_warnings_do_not_echo_record_labels() -> None:
    label = "sk-SECRET-LOOKING-LABEL"
    execution = [{**EXECUTION[0], "model_id": label}]
    report = only([record("baseline"), record("brief", execution=execution)])
    assert label not in " ".join([report.pairs[0].note, *report.warnings])
