"""Qwen Code adapter: argv, environment isolation, fixture parsing (no real CLI or model)."""

import os
import subprocess
from pathlib import Path

import httpx
import pytest

from agentstack.adapters import _common as common
from agentstack.adapters import qwen_local
from agentstack.adapters.qwen_local import QwenLocalAdapter
from agentstack.contracts import Adapter, TaskSpec

FIXTURES = Path(__file__).parents[1] / "fixtures" / "cli_outputs" / "qwen"
TASK = TaskSpec(id="q1", text="fix the typo")


class Stub:
    def __init__(self, stdout: str = "", stderr: str = "", rc: int = 0, timed_out: bool = False):
        self.proc = common.ProcessOutput(rc, stdout, stderr, 0.2, timed_out)
        self.argv: list[str] = []
        self.env: dict[str, str] | None = None

    def __call__(
        self, argv: list[str], cwd: Path, timeout_s: float, env: dict[str, str] | None = None
    ):
        self.argv, self.env = argv, env
        return self.proc


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S603, S607
    return path


def run(repo: Path, monkeypatch: pytest.MonkeyPatch, stub: Stub, readonly: bool = False):
    monkeypatch.setattr(common, "run_process", stub)
    adapter = QwenLocalAdapter(model="qwen4-test", runs_dir=repo.parent / "runs")
    return adapter.run(TASK, repo, readonly, None)


def test_satisfies_adapter_protocol() -> None:
    assert isinstance(QwenLocalAdapter(model="m"), Adapter)


def test_success_fixture(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(repo, monkeypatch, Stub((FIXTURES / "success.json").read_text()))
    assert result.ok
    assert result.session_id == "q-1"
    assert (result.tokens_in, result.tokens_out) == (800, 150)
    assert result.cost_usd == 0.0


def test_env_is_set_for_subprocess_only(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    stub = Stub((FIXTURES / "success.json").read_text())
    run(repo, monkeypatch, stub)
    assert stub.env is not None
    assert stub.env["OPENAI_BASE_URL"] == "http://127.0.0.1:8000/v1"
    assert stub.env["OPENAI_MODEL"] == "qwen4-test"
    assert stub.env["OPENAI_API_KEY"]
    assert "OPENAI_BASE_URL" not in os.environ


def test_readonly_uses_plan_and_write_uses_auto_edit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = Stub((FIXTURES / "success.json").read_text())
    run(repo, monkeypatch, stub, readonly=True)
    assert stub.argv[stub.argv.index("--approval-mode") + 1] == "plan"
    run(repo, monkeypatch, stub, readonly=False)
    assert stub.argv[stub.argv.index("--approval-mode") + 1] == "auto-edit"
    assert "--yolo" not in stub.argv
    assert "-y" not in stub.argv


def test_error_result_is_classified(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(repo, monkeypatch, Stub((FIXTURES / "error_result.json").read_text(), rc=0))
    assert not result.ok
    assert result.error_kind == "auth"


def test_tool_call_limit_exit_code(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(repo, monkeypatch, Stub(rc=qwen_local._LIMIT_EXIT))
    assert result.error_kind == "crash"
    assert "limit" in result.summary


def test_available_needs_binary_and_server(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    monkeypatch.setattr(qwen_local.shutil, "which", lambda name: "/bin/qwen")
    assert QwenLocalAdapter(model="m", client=ok).available()
    assert not QwenLocalAdapter(model="m", client=down).available()
    monkeypatch.setattr(qwen_local.shutil, "which", lambda name: None)
    assert not QwenLocalAdapter(model="m", client=ok).available()
