"""Preparation verifies shared invariants; it does not implement M4 components."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import get_type_hints

import pytest
from pydantic import ValidationError

from agentstack import contracts
from agentstack.contracts import (
    BriefDocument,
    BriefReference,
    ContextMeasurement,
    ContextRunOptions,
    ExecutionIdentity,
    LineRange,
    MapFile,
    MapSymbol,
    RenderedBrief,
    SessionIdentity,
    TaskContextState,
    TaskRecord,
    TokenComparisonPair,
    TokenComparisonReport,
    TokenEstimate,
    TokenUsage,
    worker_result_json_schema,
)

DIGEST = "a" * 64


def tokens(value: int = 10) -> TokenEstimate:
    """A labeled test estimate, never a provider measurement."""
    return TokenEstimate(value=value, method="estimate", identity="test-counter")


@pytest.mark.parametrize("method", ["reported", "tokenizer", "estimate"])
def test_empty_counts_cannot_be_labeled_known(method: str) -> None:
    with pytest.raises(ValidationError, match="unknown"):
        TokenUsage.model_validate({"method": method})


def test_unknown_usage_is_not_zero() -> None:
    assert TokenUsage().input_tokens is None
    with pytest.raises(ValidationError, match="unknown"):
        TokenUsage(input_tokens=0)
    assert TokenUsage(method="no_calls", input_tokens=0, output_tokens=0).output_tokens == 0


@pytest.mark.parametrize("count", [-1, True, 1.5])
def test_invalid_usage_counts_are_rejected(count: object) -> None:
    with pytest.raises(ValidationError):
        TokenUsage.model_validate({"method": "reported", "input_tokens": count})


@pytest.mark.parametrize("path", ["../x.py", "/x.py", "a/../x.py", "a//x.py", "x\\y.py"])
def test_map_paths_must_be_canonical_relative(path: str) -> None:
    with pytest.raises(ValidationError):
        MapFile(
            path=path, language="python", parser="python_ast", content_sha256=DIGEST, line_count=2
        )


def test_symbol_ranges_cannot_exceed_file() -> None:
    with pytest.raises(ValidationError, match="exceeds"):
        MapFile(
            path="x.py",
            language="python",
            parser="python_ast",
            content_sha256=DIGEST,
            line_count=2,
            symbols=[MapSymbol(name="f", kind="function", lines=LineRange(start=1, end=3))],
        )


def test_uninspected_file_cannot_claim_symbols() -> None:
    with pytest.raises(ValidationError, match="uninspected"):
        MapFile(path="x.bin", language="binary", parser="uninspected")


def test_brief_hash_binds_exact_utf8() -> None:
    text = "# Goal\nDo work\n"
    rendered = RenderedBrief(
        text=text, content_sha256=hashlib.sha256(text.encode()).hexdigest(), tokens=tokens()
    )
    assert rendered.text == text
    with pytest.raises(ValidationError, match="digest"):
        RenderedBrief(text=text, content_sha256=DIGEST, tokens=tokens())


def test_brief_byte_bound_handles_multibyte_text() -> None:
    text = "😀" * 1501
    with pytest.raises(ValidationError, match="byte"):
        RenderedBrief(
            text=text, content_sha256=hashlib.sha256(text.encode()).hexdigest(), tokens=tokens()
        )


@pytest.mark.parametrize("model", ["unknown", "default", "same"])
def test_session_reuse_requires_resolved_identity(model: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="resolved"):
        SessionIdentity(
            task_id="t1",
            agent="codex",
            role="worker",
            workspace=tmp_path / "wt",
            model_id=model,
            cli_version="v1",
            privacy_digest=DIGEST,
        )


def test_context_state_cannot_adopt_another_tasks_brief(tmp_path: Path) -> None:
    reference = BriefReference(
        task_id="t2", revision=1, path=tmp_path / "brief.md", content_sha256=DIGEST, tokens=tokens()
    )
    with pytest.raises(ValidationError, match="same task"):
        TaskContextState(task_id="t1", brief=reference)


def test_existing_task_state_roundtrips_with_optional_context(tmp_path: Path) -> None:
    record = TaskRecord(
        id="t1",
        repo_root=tmp_path / "project",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        text_hash="digest",
        max_usd=1,
    )
    old = record.model_dump()
    old.pop("context")
    assert TaskRecord.model_validate(old).context is None
    updated = record.model_copy(update={"context": TaskContextState(task_id="t1")})
    assert TaskRecord.model_validate_json(updated.model_dump_json()) == updated
    assert updated.context is not None
    assert "goal" not in updated.context.model_dump()
    with pytest.raises(ValidationError, match="another task"):
        TaskRecord.model_validate({**old, "context": TaskContextState(task_id="t2")})


def test_experiment_ids_are_paired_and_do_not_authorize_live_calls() -> None:
    with pytest.raises(ValidationError, match="together"):
        ContextRunOptions(experiment_id="e1")
    assert ContextRunOptions().evidence == "unverified"


def test_measurement_rejects_prompt_text_and_session_identifiers() -> None:
    observation = {
        "experiment_id": "e1",
        "sample_id": "s1",
        "task_id": "t1",
        "mode": "brief",
        "evidence": "fake",
        "created_at": datetime.now(UTC),
        "repo_hash": DIGEST,
        "base_commit": "b" * 40,
        "task_hash": DIGEST,
        "configuration_hash": DIGEST,
        "execution": [
            ExecutionIdentity(
                agent="local", role="worker", tier=1, model_id="fake-model", cli_version="fake-v1"
            )
        ],
        "provider_usage": TokenUsage(input_tokens=10, output_tokens=5, method="reported"),
        "packing_usage": TokenUsage(input_tokens=0, output_tokens=0, method="no_calls"),
        "completed": True,
        "passed": True,
    }
    assert ContextMeasurement.model_validate(observation).evidence == "fake"
    for field in ("prompt", "transcript", "session_id", "brief_text"):
        with pytest.raises(ValidationError, match="Extra"):
            ContextMeasurement.model_validate({**observation, field: "must not persist"})


def test_incomparable_pair_cannot_claim_zero_savings() -> None:
    with pytest.raises(ValidationError, match="savings"):
        TokenComparisonPair(sample_id="s1", status="unknown_usage", saved_tokens=0)


def test_complete_report_cannot_hide_unknown_pairs() -> None:
    with pytest.raises(ValidationError, match="comparable"):
        TokenComparisonReport(
            experiment_id="e1",
            evidence="fake",
            complete=True,
            pairs=[TokenComparisonPair(sample_id="s1", status="unknown_usage")],
            baseline_tokens=0,
            brief_tokens=0,
            saved_tokens=0,
        )


def test_incomplete_report_cannot_publish_partial_totals() -> None:
    with pytest.raises(ValidationError, match="aggregate totals"):
        TokenComparisonReport(
            experiment_id="e1", evidence="fake", complete=False, pairs=[], baseline_tokens=100
        )


def test_all_public_protocol_annotations_resolve() -> None:
    for name in (
        "RepositoryMapService",
        "ContextSelectionService",
        "BriefService",
        "ContextStateStore",
        "ContextSessionService",
        "ContextMeasurementStore",
        "TokenComparisonService",
        "LocalTextService",
        "TokenCounter",
    ):
        cls = getattr(contracts, name)
        for method in cls.__dict__.values():
            if callable(method) and getattr(method, "__annotations__", None):
                get_type_hints(method)


def test_worker_schema_is_still_the_same_four_required_fields() -> None:
    assert set(worker_result_json_schema()["required"]) == {
        "status",
        "summary",
        "files_changed",
        "followups",
    }
    assert BriefDocument(task_id="t1", revision=1, goal="goal").privacy_locked is False
