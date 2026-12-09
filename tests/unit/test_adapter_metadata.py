"""Malformed CLI metadata is unknown, while stdout failures retain their error class."""

import json
from pathlib import Path
from typing import Any

import pytest

from agentstack.adapters import _common as common
from agentstack.adapters.claude_code import ClaudeCodeAdapter
from agentstack.adapters.codex import CodexAdapter, parse_events
from agentstack.config import ClaudeAgent, CodexAgent
from agentstack.contracts import Adapter, TaskSpec

WORKER = {"status": "done", "summary": "ok", "files_changed": [], "followups": []}


def _adapter(name: str, root: Path) -> Adapter:
    if name == "claude":
        return ClaudeCodeAdapter(ClaudeAgent(), root / "runs")
    return CodexAdapter(CodexAgent(), root / "runs")


@pytest.mark.parametrize("name", ["claude", "codex"])
@pytest.mark.parametrize("usage", [["bad"], {"input_tokens": "bad", "output_tokens": -1}, True])
def test_malformed_usage_does_not_escape_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, usage: Any
) -> None:
    if name == "claude":
        stdout = json.dumps(
            {
                "structured_output": WORKER,
                "usage": usage,
                "session_id": ["bad"],
                "total_cost_usd": ["bad"],
            }
        )
    else:
        stdout = "\n".join(
            json.dumps(event)
            for event in [
                {"type": "thread.started", "thread_id": ["bad"]},
                {"type": "turn.completed", "usage": usage},
                {"type": "item.completed", "item": ["bad"]},
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": json.dumps(WORKER)},
                },
            ]
        )
    monkeypatch.setattr(common, "run_process", lambda *_a: common.ProcessOutput(0, stdout, "", 0.1))
    result = _adapter(name, tmp_path).run(TaskSpec(id="m", text="x"), tmp_path, True, None)
    assert result.ok
    assert result.tokens_in is None
    assert result.tokens_out is None
    assert result.cost_usd is None
    assert result.session_id is None


@pytest.mark.parametrize("name", ["claude", "codex"])
@pytest.mark.parametrize(
    ("stdout", "kind"),
    [("HTTP 401 Unauthorized", "auth"), ("HTTP 429 Too Many Requests", "rate_limit")],
)
def test_plain_stdout_errors_are_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, stdout: str, kind: str
) -> None:
    monkeypatch.setattr(common, "run_process", lambda *_a: common.ProcessOutput(1, stdout, "", 0.1))
    result = _adapter(name, tmp_path).run(TaskSpec(id="m", text="x"), tmp_path, True, None)
    assert not result.ok
    assert result.error_kind == kind
    assert stdout in result.summary


def test_one_malformed_codex_turn_keeps_total_usage_unknown() -> None:
    known = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}
    malformed = {"type": "turn.completed", "usage": ["bad"]}
    events = parse_events("\n".join(json.dumps(row) for row in [known, malformed, known]))
    assert events.tokens_in is None
    assert events.tokens_out is None
