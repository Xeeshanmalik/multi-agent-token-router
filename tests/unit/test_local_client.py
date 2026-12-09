import importlib.util
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from agentstack.backends.base import ALTERNATIVE_MAPPERS
from agentstack.backends.llamacpp import LlamaCppBackend
from agentstack.backends.ollama_mlx import OllamaBackend
from agentstack.backends.vllm_cuda import VllmBackend
from agentstack.llm.local_client import (
    CancelledError,
    CancelToken,
    FifoGate,
    LocalClient,
    LocalClientError,
    probe_reasoning,
    resolve_concurrency,
)


def _load_fake_server() -> Any:
    """Load tests/fixtures/fake_openai_server.py by path, so no `tests` package is needed."""
    path = Path(__file__).resolve().parents[1] / "fixtures" / "fake_openai_server.py"
    spec = importlib.util.spec_from_file_location("fake_openai_server", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fake_openai_server"] = module
    spec.loader.exec_module(module)
    return module


FakeOpenAIServer = _load_fake_server().FakeOpenAIServer
MSG = [{"role": "user", "content": "hi"}]


def _top(effort: str) -> dict[str, Any]:
    return {"reasoning_effort": effort}


class Answer(BaseModel):
    answer: str


def _client(server: FakeOpenAIServer, **kw: Any) -> LocalClient:
    return LocalClient(server.endpoint, server.model, _top, sleep=lambda _s: None, **kw)


def test_chat_returns_text_usage_and_duration() -> None:
    with FakeOpenAIServer(reply="hello there") as server:
        result = _client(server).chat(MSG, effort="low")
    assert result.text.strip() == "hello there"
    assert result.usage is not None
    assert result.usage.prompt_tokens == 10
    assert result.finish_reason == "stop"
    assert result.duration_s > 0


def test_reasoning_characters_are_captured_separately_from_text() -> None:
    with FakeOpenAIServer(reply="answer") as server:
        thinking = _client(server).chat(MSG, effort="high")
        silent = _client(server).chat(MSG, effort="off")
    assert thinking.reasoning_chars > 0
    assert thinking.text.strip() == "answer"
    assert silent.reasoning_chars == 0


def test_on_delta_receives_each_chunk() -> None:
    chunks: list[str] = []
    with FakeOpenAIServer(reply="a b c") as server:
        _client(server).chat(MSG, effort="low", on_delta=chunks.append)
    assert [c.strip() for c in chunks] == ["a", "b", "c"]


def test_chat_json_validates_against_model() -> None:
    with FakeOpenAIServer(json_reply='{"answer": "42"}') as server:
        assert _client(server).chat_json(MSG, Answer, effort="off") == Answer(answer="42")


def test_schema_is_sent_as_strict_json_schema_response_format() -> None:
    with FakeOpenAIServer(json_reply='{"answer": "x"}') as server:
        _client(server).chat_json(MSG, Answer, effort="off")
    fmt = server.requests[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["required"] == ["answer"]


def test_chat_json_retries_once_then_raises_on_invalid_output() -> None:
    with FakeOpenAIServer(json_reply='{"wrong": 1}') as server:
        with pytest.raises(LocalClientError, match="did not match the schema"):
            _client(server).chat_json(MSG, Answer, effort="off")
        assert len(server.requests) == 2


def test_reasoning_effort_is_set_on_every_call() -> None:
    with FakeOpenAIServer() as server:
        client = _client(server)
        client.chat(MSG, effort="off")
        client.chat(MSG, effort="xhigh")
    assert [r["reasoning_effort"] for r in server.requests] == ["off", "xhigh"]


def test_transient_5xx_is_retried() -> None:
    with FakeOpenAIServer() as server:
        server.fail_statuses = [503, 502]
        assert _client(server).chat(MSG, effort="low").text.strip() == "ok"
        assert len(server.requests) == 3


def test_retries_are_bounded() -> None:
    with FakeOpenAIServer() as server:
        server.fail_statuses = [503, 503, 503]
        with pytest.raises(LocalClientError, match="unavailable"):
            _client(server, retries=2).chat(MSG, effort="low")


def test_client_errors_are_not_retried() -> None:
    with FakeOpenAIServer() as server:
        server.fail_statuses = [400]
        with pytest.raises(LocalClientError, match="HTTP 400"):
            _client(server).chat(MSG, effort="low")
        assert len(server.requests) == 1


def test_connection_refused_is_retried_then_reported() -> None:
    client = LocalClient("http://127.0.0.1:1/v1", "m", _top, retries=1, sleep=lambda _s: None)
    with pytest.raises(LocalClientError, match="unavailable"):
        client.chat(MSG, effort="low")


def test_slow_response_times_out() -> None:
    with FakeOpenAIServer(reply="a b c d e f") as server:
        server.chunk_delay_s = 0.2
        with pytest.raises(LocalClientError, match="timed out"):
            _client(server, timeout_s=0.5).chat(MSG, effort="low")


def test_cancel_stops_a_running_call() -> None:
    token = CancelToken()
    with FakeOpenAIServer(reply=" ".join(["w"] * 50)) as server:
        server.chunk_delay_s = 0.05
        threading.Timer(0.2, token.cancel).start()
        started = time.monotonic()
        with pytest.raises(CancelledError):
            _client(server).chat(MSG, effort="low", cancel=token)
    assert time.monotonic() - started < 2.0


def test_calls_run_one_at_a_time_with_a_single_slot() -> None:
    with FakeOpenAIServer(reply="a b") as server:
        server.chunk_delay_s = 0.05
        client = _client(server, max_concurrency=1)
        threads = [
            threading.Thread(target=client.chat, args=(MSG,), kwargs={"effort": "low"})
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert server.max_active == 1
    assert len(server.requests) == 3


def test_two_slots_allow_two_concurrent_calls() -> None:
    with FakeOpenAIServer(reply="a b c") as server:
        server.chunk_delay_s = 0.1
        client = _client(server, max_concurrency=2)
        threads = [
            threading.Thread(target=client.chat, args=(MSG,), kwargs={"effort": "low"})
            for _ in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert server.max_active == 2


def test_gate_admits_waiters_in_arrival_order() -> None:
    gate = FifoGate(1)
    gate.acquire(1)
    order: list[int] = []

    def waiter(n: int) -> None:
        gate.acquire(5)
        order.append(n)
        gate.release()

    threads = []
    for n in range(4):
        t = threading.Thread(target=waiter, args=(n,))
        t.start()
        threads.append(t)
        time.sleep(0.05)  # fix the arrival order
    gate.release()
    for t in threads:
        t.join()
    assert order == [0, 1, 2, 3]


def test_queued_call_can_be_cancelled() -> None:
    gate = FifoGate(1)
    gate.acquire(1)
    token = CancelToken()
    threading.Timer(0.1, token.cancel).start()
    with pytest.raises(CancelledError, match="queued"):
        gate.acquire(5, token)


def test_queue_wait_times_out() -> None:
    gate = FifoGate(1)
    gate.acquire(1)
    with pytest.raises(LocalClientError, match="free local model slot"):
        gate.acquire(0.1)


@pytest.mark.parametrize(
    ("setting", "ram", "expected"),
    [("auto", 16, 1), ("auto", 32, 1), ("auto", 36, 2), ("auto", 64, 2), (3, 16, 3)],
)
def test_resolve_concurrency(setting: Any, ram: float, expected: int) -> None:
    assert resolve_concurrency(setting, ram) == expected


# -- reasoning_effort mapping per backend: locked in; re-verify against the real server ------


def test_mapping_ollama_uses_top_level_field() -> None:
    assert OllamaBackend("m").reasoning_params("off") == {"reasoning_effort": "none"}


def test_mapping_vllm_uses_chat_template_kwargs() -> None:
    assert VllmBackend("m").reasoning_params("high") == {
        "chat_template_kwargs": {"reasoning_effort": "high"}
    }


def test_mapping_llamacpp_uses_chat_template_kwargs() -> None:
    assert LlamaCppBackend("m").reasoning_params("xhigh") == {
        "chat_template_kwargs": {"reasoning_effort": "xhigh"}
    }


def test_probe_finds_the_mapping_the_server_honors() -> None:
    with FakeOpenAIServer(effective_mapping="template_kwargs") as server:
        found = probe_reasoning(server.endpoint, server.model, ALTERNATIVE_MAPPERS)
    assert found == "template_kwargs"


def test_probe_reports_none_when_no_mapping_has_an_effect() -> None:
    with FakeOpenAIServer(effective_mapping="template_kwargs") as server:
        assert probe_reasoning(server.endpoint, server.model, {"top": _top}) is None
