from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentstack.backends.base import Download
from agentstack.commands import backend as cmd
from agentstack.commands.smoke import SmokeResult
from agentstack.hardware import HardwareInfo
from agentstack.models import DATA_DIR, load_registry

runner = CliRunner()


def _hw(free: float, ram: float = 36) -> HardwareInfo:
    return HardwareInfo(
        os="Darwin", arch="arm64", chip="Apple M5 Max", total_ram_gb=ram, free_ram_gb=free,
        free_disk_gb=900, engines={"ollama": "/bin/ollama"}, port_8000_free=True,
    )  # fmt: skip


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cmd, "STATE_DIR", tmp_path / ".agentstack")
    monkeypatch.setattr(cmd.models, "USER_MODELS_PATH", tmp_path / "user-models.yaml")
    monkeypatch.setattr(cmd.models, "load_registry", lambda: load_registry(DATA_DIR, None))
    monkeypatch.setattr(cmd, "detect_agent_clis", lambda: [])


def test_up_refuses_oversize_profile_with_suggestion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=20))
    result = runner.invoke(cmd.app, ["up", "--detach"])
    assert result.exit_code == 1
    assert "Refusing mac-32" in result.output
    assert "mac-16" in result.output
    assert "up --profile mac-16" in result.output.replace("\n", "")


def test_up_unknown_profile_lists_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=30))
    result = runner.invoke(cmd.app, ["up", "--profile", "nope"])
    assert result.exit_code == 1
    assert "unknown profile 'nope'" in result.output


def test_up_starts_backend_when_memory_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=40))
    monkeypatch.setattr(cmd, "ensure_up", lambda backend, **_kw: started.append(backend.name))
    result = runner.invoke(cmd.app, ["up", "--detach", "--yes"])
    assert result.exit_code == 0
    assert started == ["ollama"]


def test_down_without_state_says_so() -> None:
    result = runner.invoke(cmd.app, ["down"])
    assert result.exit_code == 0
    assert "No backend started" in result.output


def test_doctor_reports_hardware_and_recommendation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=30))
    result = runner.invoke(cmd.app, ["doctor"])
    assert result.exit_code == 0
    assert "Apple M5 Max" in result.output
    assert "mac-32" in result.output


def test_doctor_smoke_runs_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=30))
    monkeypatch.setattr(cmd, "run_smoke", lambda *_a, **_kw: [SmokeResult("codex", "passed", "ok")])
    result = runner.invoke(cmd.app, ["doctor", "--smoke"])
    assert result.exit_code == 0
    assert "codex: passed" in result.output


@pytest.mark.parametrize("status", ["declined", "failed"])
def test_doctor_smoke_returns_failure_when_checks_do_not_pass(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=30))
    monkeypatch.setattr(cmd, "run_smoke", lambda *_a, **_kw: [SmokeResult("codex", status, "no")])
    assert runner.invoke(cmd.app, ["doctor", "--smoke"]).exit_code == 1


def test_bench_needs_a_running_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=30))
    monkeypatch.setattr(cmd.BackendBase, "health", lambda self, client=None: False)
    result = runner.invoke(cmd.app, ["doctor", "--bench"])
    assert result.exit_code == 1
    assert "agentstack up" in result.output


def test_bench_uses_the_guard_suggestion_when_the_plan_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    benched: list[str] = []
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=20))
    monkeypatch.setattr(cmd, "_bench", lambda plan, backend: benched.append(plan.model))
    result = runner.invoke(cmd.app, ["doctor", "--bench"])
    assert result.exit_code == 0
    assert benched == ["qwen35-9b"]
    assert "Benchmarking mac-16 instead" in result.output.replace("\n", " ")


def test_daemon_refuses_persistent_permission_to_auto_download_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentstack.backends.vllm_cuda import VllmBackend

    backend = VllmBackend("test/model", tmp_path)
    monkeypatch.setattr(
        backend, "pending_downloads", lambda: [Download(description="weights", size_gb=3)]
    )
    monkeypatch.setattr(cmd, "detect", lambda: _hw(free=40))
    monkeypatch.setattr(cmd, "build_backend", lambda *_a: backend)

    def unexpected(*_a: object, **_kw: object) -> Path:
        pytest.fail("a daemon must not be installed with persistent model-download permission")

    monkeypatch.setattr(cmd.launchd, "install", unexpected)
    monkeypatch.setattr(cmd.systemd, "install", unexpected)
    result = runner.invoke(cmd.app, ["daemon", "install", "--yes"])
    assert result.exit_code == 1
    assert "agentstack up" in result.output
