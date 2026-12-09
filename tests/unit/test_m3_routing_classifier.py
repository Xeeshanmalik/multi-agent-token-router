"""L2 classifier (§5.6): strict-schema wire format, effort, deadline and heuristic fallback."""

import json
import socket
import time
from pathlib import Path
from typing import Any

from fake_openai_server import FakeOpenAIServer
from pydantic import BaseModel

from agentstack.contracts import ClassifierOutput, RoutingContext
from agentstack.director.classifier import build_messages, classify, heuristic
from agentstack.llm.local_client import DeadlineExceededError, LocalClient, LocalClientError

VALID = {
    "task_type": "bugfix",
    "complexity": 3,
    "est_files_touched": 2,
    "needs_design": False,
    "context_tokens": 1200,
    "risk": "low",
    "multimodal": False,
    "confidence": 0.8,
    "rationale": "small fix",
}


class StubClient:
    """Records each `chat_json` call; returns a scripted output or raises."""

    def __init__(self, output: ClassifierOutput | None = None, error: Exception | None = None):
        self.output = output or ClassifierOutput.model_validate(VALID)
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def chat_json(
        self,
        messages: list[dict[str, str]],
        model_cls: type[BaseModel],
        *,
        effort: str,
        cancel: object = None,
        deadline: float | None = None,
    ) -> Any:
        self.calls.append({"messages": messages, "effort": effort, "deadline": deadline})
        if self.error is not None:
            raise self.error
        return self.output


def _ctx(tmp_path: Path, **kw: object) -> RoutingContext:
    return RoutingContext.model_validate({"repo_root": tmp_path, **kw})


def _client(server: FakeOpenAIServer) -> LocalClient:
    return LocalClient(
        server.endpoint,
        server.model,
        lambda effort: {"reasoning_effort": effort},
        retries=0,
        sleep=lambda _s: None,
    )


def _later() -> float:
    return time.monotonic() + 30


def test_request_uses_strict_classifier_schema(tmp_path: Path) -> None:
    with FakeOpenAIServer(json_reply=json.dumps(VALID)) as server:
        classify(
            _client(server), "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later()
        )
    fmt = server.requests[0]["response_format"]["json_schema"]
    assert (fmt["strict"], fmt["schema"]) == (True, ClassifierOutput.model_json_schema())


def test_request_sets_reasoning_effort_off(tmp_path: Path) -> None:
    with FakeOpenAIServer(json_reply=json.dumps(VALID)) as server:
        classify(
            _client(server), "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later()
        )
    assert server.requests[0]["reasoning_effort"] == "off"


def test_valid_reply_is_labelled_classifier(tmp_path: Path) -> None:
    with FakeOpenAIServer(json_reply=json.dumps(VALID)) as server:
        result = classify(
            _client(server), "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later()
        )
    assert (result.layer, result.output.task_type) == ("classifier", "bugfix")


def test_malformed_reply_falls_back_to_heuristic(tmp_path: Path) -> None:
    with FakeOpenAIServer(json_reply="not json at all") as server:
        result = classify(
            _client(server), "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later()
        )
    assert result.layer == "heuristic"


def test_model_down_falls_back_to_heuristic(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = LocalClient(
        f"http://127.0.0.1:{port}/v1", "m", lambda e: {}, retries=0, sleep=lambda _s: None
    )
    result = classify(client, "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later())
    assert result.note.startswith("classifier=heuristic")


def test_missing_client_falls_back_to_heuristic(tmp_path: Path) -> None:
    result = classify(None, "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later())
    assert result.layer == "heuristic"


def test_absolute_deadline_is_passed_to_client(tmp_path: Path) -> None:
    stub = StubClient()
    deadline = _later()
    classify(stub, "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=deadline)
    assert stub.calls[0]["deadline"] == deadline


def test_expired_deadline_sends_no_request(tmp_path: Path) -> None:
    with FakeOpenAIServer(json_reply=json.dumps(VALID)) as server:
        classify(
            _client(server), "Fix it", _ctx(tmp_path), tier1_hint=False, deadline=time.monotonic()
        )
    assert server.requests == []


def test_timeout_falls_back_with_timeout_label(tmp_path: Path) -> None:
    stub = StubClient(error=DeadlineExceededError("late"))
    result = classify(stub, "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later())
    assert result.note == "classifier=heuristic (local model timed out)"


def test_fallback_note_does_not_echo_error_text(tmp_path: Path) -> None:
    stub = StubClient(error=LocalClientError("leaked task content"))
    result = classify(stub, "Fix the parser", _ctx(tmp_path), tier1_hint=False, deadline=_later())
    assert "leaked" not in result.note


def test_rationale_is_truncated_to_25_words(tmp_path: Path) -> None:
    long = ClassifierOutput.model_validate({**VALID, "rationale": " ".join(["word"] * 40)})
    result = classify(
        StubClient(long), "Fix it", _ctx(tmp_path), tier1_hint=False, deadline=_later()
    )
    assert len(result.output.rationale.split()) == 25


def test_rationale_secrets_are_redacted(tmp_path: Path) -> None:
    key = "AKIA" + "Q" * 16
    leaky = ClassifierOutput.model_validate({**VALID, "rationale": f"uses {key}"})
    result = classify(
        StubClient(leaky), "Fix it", _ctx(tmp_path), tier1_hint=False, deadline=_later()
    )
    assert key not in result.output.rationale


def test_repo_map_excerpt_is_clipped_to_2k_tokens(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, repo_map_excerpt="x" * 50_000)
    user = build_messages("Fix it", ctx, tier1_hint=False)[1]["content"]
    assert len(user) < 8_000 + 200


def test_prompt_excludes_file_contents(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("SENTINEL_CONTENT\n")
    messages = build_messages("Fix app.py", _ctx(tmp_path, paths=["app.py"]), tier1_hint=False)
    assert all("SENTINEL_CONTENT" not in m["content"] for m in messages)


def test_heuristic_marks_auth_work_high_risk(tmp_path: Path) -> None:
    output = heuristic("Fix the login crash", _ctx(tmp_path), tier1_hint=False)
    assert (output.task_type, output.risk) == ("bugfix", "high")


def test_heuristic_does_not_match_inside_words(tmp_path: Path) -> None:
    output = heuristic("Update the address prefix", _ctx(tmp_path), tier1_hint=False)
    assert output.task_type == "edit"
