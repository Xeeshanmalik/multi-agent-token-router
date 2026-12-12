"""Local worker accounting never turns missing per-turn metadata into measured zero."""

import json
from pathlib import Path

import httpx
import pytest

from agentstack.adapters.builtin_local import BuiltinLocalAdapter
from agentstack.config import Config
from agentstack.contracts import TaskSpec
from agentstack.director.runtime_local import LocalAnswer, LocalServices
from agentstack.llm.local_client import FifoGate, LocalClient


def local(replies: list[dict[str, object]]) -> LocalServices:
    """Serve deterministic streaming metadata over an in-process fake transport."""

    def respond(request: httpx.Request) -> httpx.Response:
        reply = replies.pop(0)
        return httpx.Response(200, text=f"data: {json.dumps(reply)}\n\ndata: [DONE]\n\n")

    gate = FifoGate(1)
    client = LocalClient(
        "http://fake/v1",
        "fake-model",
        lambda effort: {},
        gate=gate,
        transport=httpx.MockTransport(respond),
    )
    return LocalServices(client, gate, lambda: True, "http://fake/v1")


def chunk(action: dict[str, object], usage: dict[str, int] | None) -> dict[str, object]:
    """Create a fake server chunk with explicit missing or partial usage."""
    return {"choices": [{"delta": {"content": json.dumps(action)}}], "usage": usage}


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, (None, None)),
        ({"prompt_tokens": 11}, (11, None)),
        ({"prompt_tokens": 11, "completion_tokens": 3}, (11, 3)),
    ],
)
def test_local_answer_preserves_missing_usage(
    tmp_path: Path,
    usage: dict[str, int] | None,
    expected: tuple[int | None, int | None],
) -> None:
    services = local(
        [
            chunk(
                {"status": "done", "summary": "answer", "files_changed": [], "followups": []}, usage
            )
        ]
    )
    try:
        result = LocalAnswer(services, Config(), tmp_path / "runs").run(
            TaskSpec(id="answer", text="question"), tmp_path, True, None
        )
        assert (result.tokens_in, result.tokens_out) == expected
    finally:
        services.client.close()


def test_builtin_any_missing_turn_keeps_total_unknown(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("source")
    action: dict[str, object] = {
        "tool": "read_file",
        "path": "README.md",
        "start": 1,
        "end": 1,
        "pattern": "",
        "patch": "",
        "status": "done",
        "summary": "",
        "files_changed": [],
        "followups": [],
    }
    services = local(
        [
            chunk(action, None),
            chunk(
                {**action, "tool": "finish", "summary": "done"},
                {"prompt_tokens": 10, "completion_tokens": 2},
            ),
        ]
    )
    try:
        result = BuiltinLocalAdapter(
            services.client, services.healthy, runs_dir=tmp_path / "runs"
        ).run(TaskSpec(id="worker", text="read README.md"), tmp_path, True, None)
        assert result.ok is True
        assert result.tokens_in is None
        assert result.tokens_out is None
    finally:
        services.client.close()
