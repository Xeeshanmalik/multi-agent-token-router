"""Coordinator runtime composition and local admission, without live CLI/model calls."""

import json
import threading
from pathlib import Path

import httpx
import pytest

from agentstack.adapters.fake import FakeAdapter
from agentstack.config import Config
from agentstack.contracts import AgentResult, RoutingContext, TaskSpec
from agentstack.director.runtime import build_runtime
from agentstack.director.runtime_local import LocalAnswer, LocalServices, LocalWorker
from agentstack.llm.local_client import FifoGate, LocalClient, LocalClientError


def services(reply: str) -> LocalServices:
    """A real local client over in-process fake SSE and the injected shared gate."""
    payload = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
    gate = FifoGate(1)
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake-model",
        lambda effort: {"reasoning_effort": effort},
        gate=gate,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")
        ),
    )
    return LocalServices(client, gate, lambda: True, "http://127.0.0.1:8000/v1")


def test_tier0_has_no_worker_tools_and_preserves_schema_status(tmp_path: Path) -> None:
    local = services(
        json.dumps(
            {
                "status": "done",
                "summary": "A closure captures its environment.",
                "files_changed": [],
                "followups": [],
            }
        )
    )
    try:
        result = LocalAnswer(local, Config(), tmp_path / "runs").run(
            TaskSpec(id="answer", text="What is a closure?"), tmp_path, True, None
        )
        assert result.worker_status == "done"
        assert result.ok
        assert result.cost_usd == 0
        assert result.raw_path.is_dir()
    finally:
        local.client.close()


def test_external_qwen_waits_for_shared_gate_and_reduces_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = services("unused")
    adapter = LocalWorker(local, Config(), tmp_path / "runs")
    monkeypatch.setattr(adapter._qwen, "available", lambda: True)
    dispatched = threading.Event()
    timeouts: list[float] = []
    fake = FakeAdapter(runs_dir=tmp_path / "runs")

    def run(task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        timeouts.append(task.timeout_s)
        dispatched.set()
        return fake.run(task, cwd, readonly, resume)

    monkeypatch.setattr(adapter._qwen, "run", run)
    assert adapter.available()
    local.gate.acquire(1)
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            adapter.run(TaskSpec(id="worker", text="do work", timeout_s=2), tmp_path, True, None)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=invoke)
    thread.start()
    try:
        assert not dispatched.wait(0.05)
    finally:
        local.gate.release()
        thread.join(timeout=3)
        local.client.close()
    assert not thread.is_alive()
    assert errors == []
    assert dispatched.is_set()
    assert 0 < timeouts[0] < 2


def test_qwen_queue_timeout_does_not_release_someone_elses_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = services("unused")
    worker = LocalWorker(local, Config(), tmp_path / "runs")
    monkeypatch.setattr(worker._qwen, "available", lambda: True)
    assert worker.available()
    local.gate.acquire(1)
    try:
        with pytest.raises(LocalClientError, match="timed out"):
            worker.run(TaskSpec(id="w", text="work", timeout_s=0.02), tmp_path, True, None)
        with pytest.raises(LocalClientError, match="timed out"):
            local.gate.acquire(0.02)
    finally:
        local.gate.release()
        local.client.close()


def test_builtin_fallback_uses_supplied_client_without_nested_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = services(
        json.dumps(
            {
                "tool": "finish",
                "path": "",
                "start": 0,
                "end": 0,
                "pattern": "",
                "patch": "",
                "status": "done",
                "summary": "done",
                "files_changed": [],
                "followups": [],
            }
        )
    )
    worker = LocalWorker(local, Config(), tmp_path / "runs")
    monkeypatch.setattr(worker._qwen, "available", lambda: False)
    try:
        assert worker.available()
        result = worker.run(TaskSpec(id="w", text="work", timeout_s=1), tmp_path, True, None)
        assert result.ok
        assert result.worker_status == "done"
    finally:
        local.client.close()


def test_injected_runtime_has_no_constructor_side_effects_and_closes_client(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    local = services("unused")
    runtime = build_runtime(
        repo,
        Config(),
        lambda action, cost: False,
        adapters={},
        local=local,
        db_path=tmp_path / "global/telemetry.db",
    )
    assert not (repo / ".agentstack").exists()
    assert not (tmp_path / "global").exists()
    runtime.close()
    assert local.client._http.is_closed


def test_preview_options_cannot_dispatch_even_when_given_directly_to_run(tmp_path: Path) -> None:
    fake = FakeAdapter(name="codex", tier=2, runs_dir=tmp_path / "runs")
    runtime = build_runtime(
        tmp_path,
        Config(),
        lambda action, cost: pytest.fail("preview cannot request consent"),
        adapters={("codex", 2): fake},
        db_path=tmp_path / "global/db.sqlite",
    )
    try:
        options = runtime.preview_options(agent="codex", readonly=True, max_usd=0.5)
        assert options.dry_run
        result = runtime.director.run(
            TaskSpec(id="preview", text="review code"), RoutingContext(repo_root=tmp_path), options
        )
        assert result.stop_reason == "dry_run"
        assert fake.calls == []
        assert not (tmp_path / ".agentstack").exists()
        assert not (tmp_path / "global").exists()
    finally:
        runtime.close()
