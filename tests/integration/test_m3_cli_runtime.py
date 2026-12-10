"""Public CLI over the real M3 runtime, isolated git/DBs, and scripted fake adapters only."""

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from test_m3_director_support import git, init_repo
from typer.testing import CliRunner

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.cli import app
from agentstack.commands import director as commands
from agentstack.config import Config
from agentstack.contracts import Adapter, AgentName, TaskStatus
from agentstack.director import runtime
from agentstack.director.runtime_local import LocalAnswer, LocalServices
from agentstack.llm.local_client import FifoGate, LocalClient
from agentstack.workspace.state import JsonTaskStore

runner = CliRunner()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = init_repo(tmp_path / "project")
    monkeypatch.chdir(root)
    monkeypatch.setattr(runtime, "GLOBAL_DIR", tmp_path / "global")
    monkeypatch.setattr(commands, "load_config", lambda repo: Config(verify="test -f result.txt"))
    return root


def wire(
    monkeypatch: pytest.MonkeyPatch,
    repo: Path,
    adapters: dict[tuple[AgentName, int], Adapter],
    *,
    approved: bool = True,
    local: LocalServices | None = None,
) -> list[str]:
    prompts: list[str] = []
    original = runtime.build_runtime

    def approve(action: str, cost: str) -> bool:
        prompts.append(action)
        return approved

    monkeypatch.setattr(commands, "_approve", approve)
    monkeypatch.setattr(
        runtime,
        "build_runtime",
        lambda root, config, ask: original(root, config, ask, adapters=adapters, local=local),
    )
    return prompts


def worker(repo: Path, agent: AgentName = "local", tier: int = 1) -> FakeAdapter:
    return FakeAdapter(
        name=agent,
        tier=tier,
        script=[FakeOutcome(files={"result.txt": "ok\n"})],
        runs_dir=repo / ".agentstack/runs",
    )


def test_cli_write_status_and_merge_are_isolated(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, repo, {("local", 1): worker(repo)})
    run = runner.invoke(app, ["run", "fix result.txt", "@local"])
    assert run.exit_code == 0, run.output
    record = JsonTaskStore(repo).list()[0]
    assert record.status is TaskStatus.PASSED
    assert not (repo / "result.txt").exists()
    assert record.workspace is not None
    assert (record.workspace.path / "result.txt").read_text() == "ok\n"
    assert "Merge with:" in run.output
    status = runner.invoke(app, ["status", record.id])
    assert status.exit_code == 0
    assert "passed" in status.output
    merge = runner.invoke(app, ["merge", record.id])
    assert merge.exit_code == 0, merge.output
    assert (repo / "result.txt").read_text() == "ok\n"
    assert JsonTaskStore(repo).get(record.id).status is TaskStatus.MERGED
    with sqlite3.connect(runtime.telemetry_path()) as db:
        assert db.execute("SELECT status FROM tasks WHERE id=?", (record.id,)).fetchone() == (
            "merged",
        )


def test_cli_discard_removes_only_selected_task(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, repo, {("local", 1): worker(repo)})
    assert runner.invoke(app, ["run", "fix result.txt", "@local"]).exit_code == 0
    record = JsonTaskStore(repo).list()[0]
    before = git(repo, "rev-parse", "HEAD")
    result = runner.invoke(app, ["discard", record.id])
    assert result.exit_code == 0, result.output
    assert git(repo, "rev-parse", "HEAD") == before
    assert record.workspace is not None
    assert not record.workspace.path.exists()
    assert JsonTaskStore(repo).get(record.id).status is TaskStatus.DISCARDED


def test_dry_run_quotes_cloud_without_consent_or_artifacts(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = worker(repo, "codex", 2)
    prompts = wire(monkeypatch, repo, {("codex", 2): cloud})
    result = runner.invoke(app, ["run", "fix result.txt", "@codex", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "codex tier 2" in result.output
    assert prompts == []
    assert cloud.calls == []
    assert not (repo / ".agentstack").exists()
    assert not runtime.telemetry_path().exists()


def test_declined_cloud_batch_never_dispatches(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = worker(repo, "codex", 2)
    prompts = wire(monkeypatch, repo, {("codex", 2): cloud}, approved=False)
    # Read-only bypasses verification approval, so the single prompt is cloud authorization.
    result = runner.invoke(app, ["run", "review result.txt", "@codex", "--readonly"])
    assert result.exit_code == 1, result.output
    assert len(prompts) == 1
    assert "codex" in prompts[0]
    assert cloud.calls == []
    with sqlite3.connect(runtime.telemetry_path()) as db:
        assert db.execute("SELECT COUNT(*) FROM budget_reservations").fetchone() == (0,)


def test_zero_cap_still_permits_local_work(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = worker(repo, "codex", 2)
    prompts = wire(monkeypatch, repo, {("local", 1): worker(repo), ("codex", 2): cloud})
    result = runner.invoke(app, ["run", "fix result.txt", "@local", "--max-usd", "0"])
    assert result.exit_code == 0, result.output
    assert len(prompts) == 1
    assert "verification" in prompts[0]
    assert cloud.calls == []
    assert JsonTaskStore(repo).list()[0].max_usd == 0


def test_privacy_blocks_forced_cloud_before_paid_authorization(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = worker(repo, "codex", 2)
    prompts = wire(monkeypatch, repo, {("codex", 2): cloud})
    result = runner.invoke(app, ["run", "review secrets/key.env", "@codex", "--dry-run"])
    assert result.exit_code == 1, result.output
    assert "privacy" in result.output or "local_only" in result.output
    assert prompts == []
    assert cloud.calls == []
    assert not (repo / ".agentstack").exists()


def test_status_and_unknown_ids_do_not_construct_runtime(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("status must not construct model/runtime services")

    monkeypatch.setattr(runtime, "build_runtime", forbidden)
    assert runner.invoke(app, ["status"]).exit_code == 0
    assert runner.invoke(app, ["status", "missing"]).exit_code == 1
    assert runner.invoke(app, ["discard", "../foreign"]).exit_code == 1
    assert not (repo / ".agentstack").exists()


def test_nonfinite_cap_is_rejected_without_state(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, repo, {("local", 1): worker(repo)})
    result = runner.invoke(app, ["run", "fix result.txt", "--max-usd", "nan"])
    assert result.exit_code != 0
    assert not (repo / ".agentstack").exists()


def model_services(
    reply: dict[str, object], next_reply: dict[str, object] | None = None
) -> LocalServices:
    """Provide real client request/stream/schema handling over an in-process fake transport."""
    replies = [reply] if next_reply is None else [reply, next_reply]

    def respond(request: httpx.Request) -> httpx.Response:
        current = replies.pop(0) if len(replies) > 1 else replies[0]
        payload = {"choices": [{"delta": {"content": json.dumps(current)}}]}
        return httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")

    gate = FifoGate(1)
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake-model",
        lambda effort: {},
        gate=gate,
        transport=httpx.MockTransport(respond),
    )
    return LocalServices(client, gate, lambda: True, "http://127.0.0.1:8000/v1")


def test_cli_tier0_answers_without_a_worktree_or_verification(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = model_services(
        {
            "status": "done",
            "summary": "A closure retains its environment.",
            "files_changed": [],
            "followups": [],
        }
    )
    answer = LocalAnswer(local, Config(), repo / ".agentstack/runs")
    prompts = wire(monkeypatch, repo, {("local", 0): answer}, local=local)
    result = runner.invoke(app, ["run", "What is a closure?"])
    assert result.exit_code == 0, result.output
    record = JsonTaskStore(repo).list()[0]
    assert record.status is TaskStatus.PASSED
    assert record.workspace is None
    assert record.attempts[0].role == "tier0"
    assert prompts == []
    assert local.client._http.is_closed


def test_complexity5_keeps_m7_exit_and_never_dispatches(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = model_services(
        {
            "task_type": "feature",
            "complexity": 5,
            "est_files_touched": 20,
            "needs_design": True,
            "context_tokens": 100,
            "risk": "high",
            "multimodal": False,
            "confidence": 0.9,
            "rationale": "Many independent changes.",
        }
    )
    adapter = worker(repo)
    prompts = wire(monkeypatch, repo, {("local", 1): adapter}, local=local)
    result = runner.invoke(app, ["run", "build a comprehensive platform"])
    assert result.exit_code == 3, result.output
    assert "M7" in result.output
    assert adapter.calls == []
    assert prompts == []
    record = JsonTaskStore(repo).list()[0]
    assert record.workspace is None
    assert record.stop_reason == "fanout_requires_m7"
    with sqlite3.connect(runtime.telemetry_path()) as db:
        assert db.execute("SELECT COUNT(*) FROM budget_reservations").fetchone() == (0,)


def test_unknown_cloud_cost_is_visible_and_retains_liability(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = FakeAdapter(
        name="codex",
        tier=2,
        script=[FakeOutcome(cost_usd=None)],
        runs_dir=repo / ".agentstack/runs",
    )
    prompts = wire(monkeypatch, repo, {("codex", 2): cloud})
    result = runner.invoke(app, ["run", "review result.txt", "@codex", "--readonly"])
    assert result.exit_code == 0, result.output
    assert len(prompts) == 1
    assert "additional cost unknown" in result.output
    assert JsonTaskStore(repo).list()[0].has_unknown_cost
    with sqlite3.connect(runtime.telemetry_path()) as db:
        assert db.execute("SELECT status,reserved_usd FROM budget_reservations").fetchone() == (
            "unknown",
            3.0,
        )


def test_missing_verify_command_stops_before_worker_dispatch(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(commands, "load_config", lambda repo: Config())
    adapter = worker(repo)
    wire(monkeypatch, repo, {("local", 1): adapter})
    result = runner.invoke(app, ["run", "fix result.txt", "@local"])
    assert result.exit_code == 1
    assert "configure verify" in result.output
    assert adapter.calls == []
    assert not (repo / ".agentstack").exists()


def test_cli_cancellation_returns_130_and_keeps_terminal_state(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = worker(repo)

    def interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(adapter, "run", interrupt)
    wire(monkeypatch, repo, {("local", 1): adapter})
    result = runner.invoke(app, ["run", "fix result.txt", "@local"])
    assert result.exit_code == 130, result.output
    record = JsonTaskStore(repo).list()[0]
    assert record.status is TaskStatus.FAILED
    assert record.stop_reason is not None
    assert record.stop_reason.startswith("cancelled")
    assert not (repo / "result.txt").exists()


def test_fanout_cannot_reroute_into_unapproved_low_cost_cloud_call(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = {
        "task_type": "feature",
        "complexity": 5,
        "est_files_touched": 20,
        "needs_design": True,
        "context_tokens": 100,
        "risk": "low",
        "multimodal": False,
        "confidence": 0.9,
        "rationale": "Independent changes.",
    }
    local = model_services(first, {**first, "complexity": 3})
    cloud = FakeAdapter(name="codex", tier=2, runs_dir=repo / ".agentstack/runs")
    prompts = wire(monkeypatch, repo, {("codex", 2): cloud}, local=local)
    result = runner.invoke(
        app,
        [
            "run",
            "implement a platform",
            "@codex",
            "--readonly",
            "--max-usd",
            "0.5",
        ],
    )
    assert result.exit_code == 3, result.output
    assert prompts == []
    assert cloud.calls == []
    assert JsonTaskStore(repo).list()[0].stop_reason == "fanout_requires_m7"


def test_diff_stat_redacts_secret_bearing_filename(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "sk-" + "s" * 24
    name = token + ".txt"
    (repo / name).write_text("original")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", "baseline")
    adapter = FakeAdapter(
        script=[FakeOutcome(files={name: "changed", "result.txt": "ok\n"})],
        runs_dir=repo / ".agentstack/runs",
    )
    wire(monkeypatch, repo, {("local", 1): adapter})
    result = runner.invoke(app, ["run", "fix result.txt", "@local"])
    assert result.exit_code == 0, result.output
    assert token not in result.output
    assert "[REDACTED]" in result.output
