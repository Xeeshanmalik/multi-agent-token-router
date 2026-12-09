"""Coordinator-owned compatibility and handoff tests; no M3 services or live agents."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast, get_type_hints

import pytest
from pydantic import ValidationError
from rich.console import Console

from agentstack.adapters import _common as common
from agentstack.adapters.builtin_local import BuiltinLocalAdapter
from agentstack.adapters.claude_code import ClaudeCodeAdapter
from agentstack.adapters.codex import CodexAdapter
from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.adapters.google import GoogleAdapter
from agentstack.adapters.qwen_local import QwenLocalAdapter
from agentstack.backends.base import BackendBase
from agentstack.commands import smoke
from agentstack.config import ClaudeAgent, CodexAgent, Config
from agentstack.contracts import (
    Adapter,
    AgentResult,
    BudgetService,
    RoutingService,
    RunOptions,
    TaskRecord,
    TaskSpec,
    VerifyResult,
    WorkerStatus,
)
from agentstack.llm.local_client import ChatResult, LocalClient


def test_legacy_result_has_unknown_worker_status() -> None:
    result = AgentResult(
        ok=True,
        summary="legacy",
        files_changed=[],
        followups=[],
        session_id=None,
        tokens_in=None,
        tokens_out=None,
        cost_usd=None,
        duration_s=0,
        raw_path=Path("runs"),
    )
    assert result.worker_status is None
    assert AgentResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("amount", [-1, float("inf"), float("nan"), True])
def test_approved_cloud_caps_cannot_be_negative_or_nonfinite(amount: float) -> None:
    with pytest.raises(ValidationError):
        RunOptions(approved_cloud_caps={"codex": amount})


def test_zero_task_cap_is_representable_for_local_only_admission() -> None:
    assert RunOptions(max_usd=0).max_usd == 0


def test_new_task_records_round_trip_without_embedding_task_text() -> None:
    record = TaskRecord(
        id="t1",
        repo_root=Path("/repo"),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        text_hash="digest",
        max_usd=1,
    )
    assert TaskRecord.model_validate_json(record.model_dump_json()) == record
    assert "text" not in record.model_dump()


def test_contract_protocol_annotations_are_resolvable_through_public_surface() -> None:
    assert get_type_hints(RoutingService.route)["return"].__name__ == "RoutingDecision"
    assert get_type_hints(BudgetService.settle)["return"] is type(None)


def test_verification_tail_rejects_more_than_200_lines(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="200 lines"):
        VerifyResult(
            passed=False,
            returncode=1,
            timed_out=False,
            duration_s=1,
            raw_path=tmp_path,
            failure_tail="line\n" * 201,
        )


@pytest.mark.parametrize("name", ["claude", "codex", "google", "qwen", "builtin", "fake"])
@pytest.mark.parametrize("status", ["done", "partial", "failed"])
def test_all_adapters_retain_worker_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, status: WorkerStatus
) -> None:
    worker = {"status": status, "summary": "result", "files_changed": [], "followups": []}
    if name == "codex":
        stdout = json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "agent_message",
                    "text": json.dumps(worker),
                },
            }
        )
    else:
        stdout = json.dumps({"structured_output": worker})
    monkeypatch.setattr(common, "run_process", lambda *_a: common.ProcessOutput(0, stdout, "", 0.1))
    runs = tmp_path / "runs"
    adapter: Adapter
    if name == "claude":
        adapter = ClaudeCodeAdapter(ClaudeAgent(), runs)
    elif name == "codex":
        adapter = CodexAdapter(CodexAgent(), runs)
    elif name == "google":
        adapter = GoogleAdapter(runs_dir=runs)
    elif name == "qwen":
        adapter = QwenLocalAdapter("fake", runs_dir=runs)
    elif name == "builtin":
        action = {
            **worker,
            "tool": "finish",
            "path": "",
            "start": 0,
            "end": 0,
            "pattern": "",
            "patch": "",
        }
        client = SimpleNamespace(
            model="fake",
            chat=lambda *_a, **_kw: ChatResult(
                text=json.dumps(action),
                usage=None,
                duration_s=0,
            ),
        )
        adapter = BuiltinLocalAdapter(cast(LocalClient, client), lambda: True, runs_dir=runs)
    else:
        adapter = FakeAdapter(
            script=[
                FakeOutcome(kind="fail" if status == "failed" else "pass", worker_status=status)
            ],
            runs_dir=runs,
        )
    result = adapter.run(TaskSpec(id="t1", text="test"), tmp_path, True, None)
    assert result.worker_status == status
    assert result.ok is (status != "failed")


def test_fake_can_express_unknown_success_for_legacy_review_rejection(tmp_path: Path) -> None:
    adapter = FakeAdapter(script=[FakeOutcome(worker_status=None)], runs_dir=tmp_path / "runs")
    result = adapter.run(TaskSpec(id="t1", text="test"), tmp_path, True, None)
    assert result.ok
    assert result.worker_status is None


def test_smoke_does_not_approve_a_partial_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(script=[FakeOutcome(worker_status="partial")], runs_dir=tmp_path / "runs")
    backend = cast(
        BackendBase,
        SimpleNamespace(
            endpoint=lambda: "http://127.0.0.1:8000/v1",
            model_id=lambda: "fake",
            reasoning_params=lambda _e: {},
            health=lambda: True,
        ),
    )
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("codex", "codex", adapter)])
    monkeypatch.setattr(smoke.shutil, "which", lambda _n: "/bin/fake")
    monkeypatch.setattr(smoke, "confirm", lambda *_a, **_kw: True)
    checks = smoke.run_smoke(Config(), backend, 36, tmp_path / "runs", yes=False, console=Console())
    assert checks[0].status == "failed"
