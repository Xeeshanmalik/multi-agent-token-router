"""Create/update: authority, dedup, revisions, privacy and local compression."""

import time

import pytest
from test_m4_brief_fakes import REPORTED, FakeCounter, FakeLocal, make_pack, make_ref, make_task

from agentstack.context.brief_compress import Compressor, combine_usage
from agentstack.context.briefs import BriefBuilder
from agentstack.contracts import BriefDocument, BriefUpdate, TokenEstimate, TokenUsage

LONG_FAILURE = "trace line\n" * 500


def _builder(local: FakeLocal | None = None) -> BriefBuilder:
    return BriefBuilder(local, FakeCounter())


def _first(builder: BriefBuilder) -> BriefDocument:
    return builder.create(
        make_task(),
        make_pack(),
        acceptance=["tests pass"],
        constraints=["no new dependencies"],
        deadline=None,
    )


def test_create_is_revision_one_with_explicit_requirements() -> None:
    brief = _first(_builder())
    assert brief.revision == 1
    assert brief.goal == "Fix the login handler"
    assert brief.acceptance == ["tests pass"]
    assert brief.constraints == ["no new dependencies"]
    assert brief.relevant == [make_ref()]
    assert brief.local_usage.method == "no_calls"


def test_create_refuses_a_selection_for_another_task() -> None:
    with pytest.raises(ValueError, match="different task"):
        _builder().create(make_task("t1"), make_pack("t2"), deadline=None)


def test_update_refuses_a_selection_for_another_task() -> None:
    builder = _builder()
    with pytest.raises(ValueError, match="different task"):
        builder.update(_first(builder), BriefUpdate(selection=make_pack("t2")), deadline=None)


def test_update_preserves_requirements_and_increments_revision_once() -> None:
    builder = _builder()
    first = _first(builder)
    second = builder.update(first, BriefUpdate(findings=["found it"]), deadline=None)
    third = builder.update(second, BriefUpdate(decisions=["use a lock"]), deadline=None)
    assert [second.revision, third.revision] == [2, 3]
    assert (third.goal, third.acceptance, third.constraints) == (
        first.goal,
        first.acceptance,
        first.constraints,
    )
    assert third.findings == ["found it"]


def test_findings_decisions_and_questions_are_deduplicated() -> None:
    builder = _builder()
    update = BriefUpdate(
        findings=["Race in cache", "race  in   CACHE", "  "],
        decisions=["lock it", "lock it"],
        open_questions=["why?", "WHY?"],
    )
    brief = builder.update(_first(builder), update, deadline=None)
    brief = builder.update(brief, update, deadline=None)
    assert brief.findings == ["Race in cache"]
    assert brief.decisions == ["lock it"]
    assert brief.open_questions == ["why?"]


def test_new_selection_replaces_relevant_files_and_none_keeps_them() -> None:
    builder = _builder()
    kept = builder.update(_first(builder), BriefUpdate(), deadline=None)
    assert kept.relevant == [make_ref()]
    other = make_pack(refs=[make_ref("b.py", 1, 2), make_ref("b.py", 1, 2)])
    replaced = builder.update(kept, BriefUpdate(selection=other), deadline=None)
    assert replaced.relevant == [make_ref("b.py", 1, 2)]


def test_last_failure_is_retained_until_replaced() -> None:
    builder = _builder()
    failed = builder.update(_first(builder), BriefUpdate(last_failure="boom"), deadline=None)
    later = builder.update(failed, BriefUpdate(findings=["x"]), deadline=None)
    assert later.last_failure == "boom"


def test_privacy_lock_survives_a_public_looking_summary() -> None:
    builder = _builder(FakeLocal("nothing sensitive here, all public"))
    locked = builder.update(_first(builder), BriefUpdate(privacy_locked=True), deadline=None)
    after = builder.update(
        locked,
        BriefUpdate(last_failure=LONG_FAILURE, privacy_locked=False),
        deadline=None,
    )
    assert after.privacy_locked


def test_long_failure_is_compressed_locally_with_cap_and_deadline() -> None:
    local = FakeLocal("root cause: missing await")
    builder = _builder(local)
    deadline = time.monotonic() + 60
    brief = builder.update(
        _first(builder), BriefUpdate(last_failure=LONG_FAILURE), deadline=deadline
    )
    assert brief.last_failure == "root cause: missing await"
    assert [(cap, when) for _, cap, when in local.calls] == [(300, deadline)]
    assert brief.local_usage == REPORTED


def test_short_content_needs_no_model_call() -> None:
    local = FakeLocal()
    builder = _builder(local)
    builder.update(_first(builder), BriefUpdate(last_failure="short"), deadline=None)
    assert local.calls == []


def test_usage_covers_only_the_current_revision() -> None:
    builder = _builder(FakeLocal())
    heavy = builder.update(_first(builder), BriefUpdate(last_failure=LONG_FAILURE), deadline=None)
    quiet = builder.update(heavy, BriefUpdate(findings=["y"]), deadline=None)
    assert quiet.local_usage.method == "no_calls"


def test_model_down_uses_a_deterministic_bounded_fallback_and_unknown_usage() -> None:
    builder = _builder(FakeLocal(error=ConnectionError("down")))
    update = BriefUpdate(last_failure=LONG_FAILURE + "FINAL")
    one = builder.update(_first(builder), update, deadline=None)
    two = builder.update(_first(builder), update, deadline=None)
    assert one.last_failure == two.last_failure
    assert one.last_failure.endswith("FINAL")
    assert len(one.last_failure) <= 1200
    assert one.local_usage == TokenUsage()  # unknown, not zero


def test_absent_local_service_falls_back_without_claiming_calls() -> None:
    builder = _builder(None)
    brief = builder.update(_first(builder), BriefUpdate(last_failure=LONG_FAILURE), deadline=None)
    assert len(brief.last_failure) <= 1200
    assert brief.local_usage.method == "no_calls"


def test_expired_deadline_skips_the_call() -> None:
    local = FakeLocal()
    builder = _builder(local)
    brief = builder.update(
        _first(builder),
        BriefUpdate(last_failure=LONG_FAILURE),
        deadline=time.monotonic() - 1,
    )
    assert local.calls == []
    assert len(brief.last_failure) <= 1200


@pytest.mark.parametrize("bad", ["", "   ", "w " * 2000])
def test_empty_or_oversized_summary_is_rejected_but_usage_is_kept(bad: str) -> None:
    builder = _builder(FakeLocal(bad))
    brief = builder.update(_first(builder), BriefUpdate(last_failure=LONG_FAILURE), deadline=None)
    assert brief.last_failure == LONG_FAILURE[-1200:]
    assert brief.local_usage == REPORTED


def test_missing_usage_from_the_service_stays_unknown() -> None:
    builder = _builder(FakeLocal(usage=TokenUsage()))
    brief = builder.update(_first(builder), BriefUpdate(last_failure=LONG_FAILURE), deadline=None)
    assert brief.local_usage.method == "unknown"
    assert brief.local_usage.input_tokens is None


def test_many_findings_keep_the_newest_verbatim_and_summarize_the_rest() -> None:
    local = FakeLocal("older work recap")
    builder = _builder(local)
    findings = [f"finding number {i} " + "d" * 300 for i in range(12)]
    brief = builder.update(_first(builder), BriefUpdate(findings=findings), deadline=None)
    assert brief.findings[0] == "Earlier findings (summarized): older work recap"
    assert brief.findings[1:] == [f.strip() for f in findings[-5:]]
    assert local.calls[0][1] == 200


def test_findings_fallback_keeps_the_newest() -> None:
    builder = _builder(None)
    findings = [f"finding number {i} " + "d" * 300 for i in range(12)]
    brief = builder.update(_first(builder), BriefUpdate(findings=findings), deadline=None)
    assert brief.findings[-1] == findings[-1].strip()
    assert sum(len(f) for f in brief.findings) <= 2000


def test_combined_usage_sums_and_downgrades_to_the_weakest_method() -> None:
    estimate = TokenUsage(input_tokens=1, output_tokens=2, method="estimate", identity="other")
    total = combine_usage([REPORTED, estimate])
    assert (total.input_tokens, total.output_tokens, total.method) == (101, 22, "estimate")
    assert total.identity is None


def test_combined_usage_with_any_unknown_is_unknown() -> None:
    assert combine_usage([REPORTED, TokenUsage()]) == TokenUsage()


class ByteCounter:
    """Conservative UTF-8 byte upper bound, independent of character count."""

    def count(self, text: str) -> TokenEstimate:
        return TokenEstimate(
            value=len(text.encode("utf-8")), method="byte_upper_bound", identity="bytes"
        )


@pytest.mark.parametrize("text", ["x" * 500, "界" * 1000, "😀" * 2000])
def test_failure_fallback_obeys_actual_counter_and_keeps_the_tail(text: str) -> None:
    counter = ByteCounter()
    compressor = Compressor(None, counter, None)
    result = compressor.failure(text + "END")
    assert counter.count(result).value <= 300
    assert result.endswith("END")
    assert compressor.usage.method == "no_calls"


def test_character_short_but_token_heavy_failure_is_compressed() -> None:
    local = FakeLocal("bounded summary")
    compressor = Compressor(local, ByteCounter(), None)
    assert compressor.failure("界" * 400) == "bounded summary"
    assert local.calls[0][1] == 300


def test_model_down_failure_fallback_is_still_token_bounded() -> None:
    counter = ByteCounter()
    compressor = Compressor(FakeLocal(error=ConnectionError("down")), counter, None)
    assert counter.count(compressor.failure("界" * 500)).value <= 300
    assert compressor.usage.method == "unknown"
