"""Smoke checks use fake adapters and never invoke an agent or a model."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.backends.base import BackendBase
from agentstack.commands import smoke
from agentstack.config import Config


@pytest.fixture
def backend() -> BackendBase:
    return cast(
        BackendBase,
        SimpleNamespace(
            endpoint=lambda: "http://127.0.0.1:8000/v1",
            model_id=lambda: "test-model",
            reasoning_params=lambda effort: {},
            health=lambda: True,
        ),
    )


def test_smoke_runs_readonly_in_a_scratch_repo(
    tmp_path: Path, backend: BackendBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("codex", "codex", adapter)])
    monkeypatch.setattr(smoke.shutil, "which", lambda _b: "/bin/test")
    approvals: list[bool] = []

    def approve(*_a: object, **kwargs: Any) -> bool:
        approvals.append(kwargs["yes"])
        return True

    monkeypatch.setattr(smoke, "confirm", approve)
    results = smoke.run_smoke(Config(), backend, 36, tmp_path / "runs", yes=True, console=Console())
    assert results[0].status == "passed"
    assert approvals == [True]
    call = adapter.calls[0]
    assert call.readonly
    assert call.cwd != tmp_path
    assert not call.cwd.exists()  # scratch repository was cleaned up
    assert (tmp_path / "runs").is_dir()


def test_smoke_does_not_run_without_consent(
    tmp_path: Path, backend: BackendBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("codex", "codex", adapter)])
    monkeypatch.setattr(smoke.shutil, "which", lambda _b: "/bin/test")
    monkeypatch.setattr(smoke, "confirm", lambda *_a, **_kw: False)
    results = smoke.run_smoke(
        Config(), backend, 36, tmp_path / "runs", yes=False, console=Console()
    )
    assert results[0].status == "declined"
    assert adapter.calls == []


def test_smoke_skips_missing_clis_before_asking_consent(
    tmp_path: Path, backend: BackendBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("gemini", "gemini", adapter)])
    monkeypatch.setattr(smoke.shutil, "which", lambda _b: None)

    def unexpected(*_a: object, **_kw: object) -> bool:
        pytest.fail("missing CLI must not request consent")

    monkeypatch.setattr(smoke, "confirm", unexpected)
    results = smoke.run_smoke(Config(), backend, 36, tmp_path / "runs", yes=True, console=Console())
    assert results[0].status == "skipped"
    assert adapter.calls == []


def test_smoke_skips_local_worker_without_starting_a_server(
    tmp_path: Path, backend: BackendBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(runs_dir=tmp_path / "runs")
    monkeypatch.setattr(backend, "health", lambda: False)
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("builtin_local", None, adapter)])
    results = smoke.run_smoke(Config(), backend, 36, tmp_path / "runs", yes=True, console=Console())
    assert results[0].status == "skipped"
    assert adapter.calls == []


def test_smoke_reports_adapter_errors_without_running_other_real_agents(
    tmp_path: Path, backend: BackendBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = FakeAdapter(script=[FakeOutcome(kind="auth")], runs_dir=tmp_path / "runs")
    monkeypatch.setattr(smoke, "_candidates", lambda *_a: [("claude", "claude", adapter)])
    monkeypatch.setattr(smoke.shutil, "which", lambda _b: "/bin/test")
    monkeypatch.setattr(smoke, "confirm", lambda *_a, **_kw: True)
    results = smoke.run_smoke(Config(), backend, 36, tmp_path / "runs", yes=True, console=Console())
    assert results[0].status == "failed"
    assert "auth" in results[0].detail
