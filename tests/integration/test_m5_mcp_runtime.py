"""MCP over the real coordinator facade and Director, with a fake local provider only."""

import io
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from test_m3_director_support import init_repo

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config
from agentstack.contracts import TaskRecord
from agentstack.director.runtime import Approval, Runtime, build_runtime
from agentstack.surfaces.mcp import serve_stdio
from agentstack.surfaces.service import RuntimeSurfaceService
from agentstack.workspace.state import JsonTaskStore


def _frames(*requests: dict[str, object]) -> str:
    initial = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "fake-client", "version": "1"},
        },
    }
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    return "".join(json.dumps(frame) + "\n" for frame in (initial, initialized, *requests))


def test_mcp_readonly_delegate_reaches_real_guarded_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setattr("agentstack.surfaces.service.load_config", lambda repo: Config())
    adapter = FakeAdapter(default=FakeOutcome(summary="public result"), runs_dir=tmp_path / "runs")

    def factory(
        root: Path, config: Config, approve: Approval, progress: Callable[[TaskRecord], None]
    ) -> Runtime:
        return build_runtime(
            root,
            config,
            approve,
            adapters={("local", 1): adapter},
            db_path=tmp_path / "db",
            progress=progress,
        )

    service = RuntimeSurfaceService(repo, channel="mcp", runtime_factory=factory)
    output = io.StringIO()
    request = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "delegate",
            "arguments": {"task": "review README.md", "agent": "local", "readonly": True},
        },
    }
    serve_stdio(service, input=io.StringIO(_frames(request)), output=output)
    response = json.loads(output.getvalue().splitlines()[-1])["result"]["structuredContent"]
    assert response["ok"] is True
    assert response["task"]["status"] == "passed"
    assert len(adapter.calls) == 1
    record = JsonTaskStore(repo).get(response["task"]["task_id"])
    assert record.context is not None
    assert record.context.brief is not None
    assert record.context.brief.path.is_file()


def test_mcp_write_without_form_capability_does_not_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setattr(
        "agentstack.surfaces.service.load_config", lambda repo: Config(verify="true")
    )
    adapter = FakeAdapter(
        script=[FakeOutcome(files={"result.txt": "ok"})], runs_dir=tmp_path / "runs"
    )

    def factory(
        root: Path, config: Config, approve: Approval, progress: Callable[[TaskRecord], None]
    ) -> Runtime:
        return build_runtime(
            root,
            config,
            approve,
            adapters={("local", 1): adapter},
            db_path=tmp_path / "db",
            progress=progress,
        )

    service = RuntimeSurfaceService(repo, channel="mcp", runtime_factory=factory)
    output = io.StringIO()
    request = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "delegate", "arguments": {"task": "fix result.txt", "agent": "local"}},
    }
    serve_stdio(service, input=io.StringIO(_frames(request)), output=output)
    response = json.loads(output.getvalue().splitlines()[-1])["result"]["structuredContent"]
    assert response["ok"] is False
    assert response["needs_approval"] is True
    assert adapter.calls == []
    assert not (repo / "result.txt").exists()
