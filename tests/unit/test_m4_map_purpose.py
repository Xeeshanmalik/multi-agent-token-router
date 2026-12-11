"""Purpose generation through the injected local service, its fallback and usage truthfulness."""

import time

from test_m4_map_support import FakeCounter, FakeLocal, later

from agentstack.context.map_purpose import PurposeWriter, combined_usage, summarizer_identity
from agentstack.contracts import LineRange, MapSymbol, TokenUsage

SYMBOLS = [MapSymbol(name="Store", kind="class", lines=LineRange(start=1, end=3))]
MODEL_ID = summarizer_identity("fake-local/1", 40, "fake-words/1")
FALLBACK_ID = summarizer_identity("fallback/deterministic", 40, "fake-words/1")


def _writer(local: FakeLocal | None, *, max_tokens: int = 40, deadline: float | None = None):
    return PurposeWriter(
        local,  # type: ignore[arg-type]
        FakeCounter(),
        max_tokens,
        later() if deadline is None else deadline,
        MODEL_ID,
        FALLBACK_ID,
    )


def test_call_carries_requested_token_cap() -> None:
    local = FakeLocal()
    _writer(local, max_tokens=12).purpose("a.py", "python", SYMBOLS, "x = 1")
    assert local.calls[0]["max_tokens"] == 12


def test_call_carries_absolute_deadline() -> None:
    local = FakeLocal()
    deadline = later(9)
    _writer(local, deadline=deadline).purpose("a.py", "python", SYMBOLS, "x = 1")
    assert local.calls[0]["deadline"] == deadline


def test_model_purpose_is_tagged_with_summarizer_identity() -> None:
    made = _writer(FakeLocal()).purpose("a.py", "python", SYMBOLS, "x = 1")
    assert made.identity == MODEL_ID


def test_purpose_is_collapsed_to_one_line() -> None:
    made = _writer(FakeLocal("Loads\n  the   store\r\nquickly")).purpose("a.py", "python", [], "")
    assert made.text == "Loads the store quickly"


def test_purpose_is_trimmed_to_token_cap() -> None:
    made = _writer(FakeLocal("one two three four five"), max_tokens=3).purpose("a", "text", [], "")
    assert made.text == "one two three"


def test_purpose_secrets_are_redacted() -> None:
    key = "AKIA" + "Q" * 16
    made = _writer(FakeLocal(f"Uses {key} to upload")).purpose("a.py", "python", [], "")
    assert key not in made.text


def test_failure_falls_back_with_fallback_identity() -> None:
    made = _writer(FakeLocal(error=RuntimeError("down"))).purpose("a.py", "python", SYMBOLS, "")
    assert (made.text, made.identity) == ("python file defining Store", FALLBACK_ID)


def test_after_failure_no_further_calls_are_made() -> None:
    local = FakeLocal(error=RuntimeError("down"))
    writer = _writer(local)
    writer.purpose("a.py", "python", [], "")
    writer.purpose("b.py", "python", [], "")
    assert len(local.calls) == 1


def test_expired_deadline_makes_no_call() -> None:
    local = FakeLocal()
    _writer(local, deadline=time.monotonic()).purpose("a.py", "python", [], "")
    assert local.calls == []


def test_missing_service_uses_fallback() -> None:
    assert _writer(None).purpose("a.py", "python", SYMBOLS, "").identity == FALLBACK_ID


def test_prompt_is_bounded() -> None:
    local = FakeLocal()
    _writer(local).purpose("a.py", "python", [], "x" * 100_000)
    assert len(str(local.calls[0]["text"])) < 5_000


def test_no_calls_usage_is_explicit_zero() -> None:
    assert combined_usage([]) == TokenUsage(input_tokens=0, output_tokens=0, method="no_calls")


def test_reported_usage_is_summed() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=4, method="reported", identity="m")
    assert (combined_usage([usage, usage]).input_tokens, combined_usage([usage]).method) == (
        20,
        "reported",
    )


def test_failed_call_makes_usage_unknown() -> None:
    writer = _writer(FakeLocal(error=RuntimeError("down")))
    writer.purpose("a.py", "python", [], "")
    assert combined_usage(writer.usages).method == "unknown"


def test_mixed_methods_make_usage_unknown() -> None:
    reported = TokenUsage(input_tokens=1, output_tokens=1, method="reported", identity="m")
    estimate = TokenUsage(input_tokens=1, output_tokens=1, method="estimate", identity="m")
    assert combined_usage([reported, estimate]) == TokenUsage()


def test_long_identity_is_hashed_within_record_limit() -> None:
    assert len(summarizer_identity("x" * 500, 40, "c")) <= 300
