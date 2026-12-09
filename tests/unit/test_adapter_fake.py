"""Fake adapter: scripted outcomes the M3 orchestrator tests rely on."""

from pathlib import Path

import pytest

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.contracts import Adapter, TaskSpec

TASK = TaskSpec(id="f1", text="do it")


@pytest.fixture
def cwd(tmp_path: Path) -> Path:
    path = tmp_path / "wt"
    path.mkdir()
    return path


def make(script: list[FakeOutcome], tmp_path: Path) -> FakeAdapter:
    return FakeAdapter(script=script, runs_dir=tmp_path / "runs")


def test_satisfies_adapter_protocol(tmp_path: Path) -> None:
    assert isinstance(make([], tmp_path), Adapter)


def test_default_outcome_passes(cwd: Path, tmp_path: Path) -> None:
    result = make([], tmp_path).run(TASK, cwd, False, None)
    assert result.ok
    assert result.error_kind == "none"


def test_fail_then_pass_sequence(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(kind="fail", summary="nope"), FakeOutcome(kind="pass")], tmp_path)
    first = adapter.run(TASK, cwd, False, None)
    second = adapter.run(TASK, cwd, False, None)
    assert (first.ok, first.summary, first.error_kind) == (False, "nope", "none")
    assert second.ok


def test_rate_limit_outcome(cwd: Path, tmp_path: Path) -> None:
    result = make([FakeOutcome(kind="rate_limit")], tmp_path).run(TASK, cwd, False, None)
    assert not result.ok
    assert result.error_kind == "rate_limit"


def test_timeout_outcome_reports_full_timeout(cwd: Path, tmp_path: Path) -> None:
    task = TaskSpec(id="f1", text="x", timeout_s=42)
    result = make([FakeOutcome(kind="timeout")], tmp_path).run(task, cwd, False, None)
    assert result.error_kind == "timeout"
    assert result.duration_s == 42


def test_cost_and_tokens_are_configurable(cwd: Path, tmp_path: Path) -> None:
    outcome = FakeOutcome(tokens_in=7, tokens_out=3, cost_usd=0.25)
    result = make([outcome], tmp_path).run(TASK, cwd, False, None)
    assert (result.tokens_in, result.tokens_out, result.cost_usd) == (7, 3, 0.25)


def test_files_are_written_and_reported(cwd: Path, tmp_path: Path) -> None:
    outcome = FakeOutcome(files={"pkg/m.py": "x = 1\n"})
    result = make([outcome], tmp_path).run(TASK, cwd, False, None)
    assert (cwd / "pkg" / "m.py").read_text() == "x = 1\n"
    assert result.files_changed == ["pkg/m.py"]


def test_error_outcome_writes_nothing(cwd: Path, tmp_path: Path) -> None:
    outcome = FakeOutcome(kind="crash", files={"m.py": "x"})
    make([outcome], tmp_path).run(TASK, cwd, False, None)
    assert not (cwd / "m.py").exists()


def test_files_changed_can_be_declared_without_writing(cwd: Path, tmp_path: Path) -> None:
    result = make([FakeOutcome(files_changed=["a.py"])], tmp_path).run(TASK, cwd, False, None)
    assert result.files_changed == ["a.py"]


def test_write_outside_cwd_is_refused(cwd: Path, tmp_path: Path) -> None:
    outcome = FakeOutcome(files={"../evil.txt": "x"})
    with pytest.raises(ValueError, match="outside"):
        make([outcome], tmp_path).run(TASK, cwd, False, None)
    assert not (tmp_path / "evil.txt").exists()


def test_calls_are_recorded(cwd: Path, tmp_path: Path) -> None:
    adapter = make([], tmp_path)
    adapter.run(TASK, cwd, True, "sess-1")
    call = adapter.calls[0]
    assert (call.task_id, call.cwd, call.readonly, call.resume) == ("f1", cwd, True, "sess-1")


def test_session_resume_is_echoed(cwd: Path, tmp_path: Path) -> None:
    result = make([], tmp_path).run(TASK, cwd, False, "sess-7")
    assert result.session_id == "sess-7"


def test_availability_flag(tmp_path: Path) -> None:
    assert not FakeAdapter(is_available=False, runs_dir=tmp_path).available()


def test_outcome_loads_from_fixture(cwd: Path, tmp_path: Path) -> None:
    fixture = tmp_path / "o.json"
    fixture.write_text('{"kind": "auth", "summary": "logged out"}')
    adapter = make([FakeOutcome.from_fixture(fixture)], tmp_path)
    assert adapter.run(TASK, cwd, False, None).error_kind == "auth"


# -- read-only runs -----------------------------------------------------------------------------


def test_readonly_run_without_changes_replays_unchanged(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(summary="audit done")], tmp_path)
    result = adapter.run(TASK, cwd, readonly=True, resume=None)
    assert result.ok is True
    assert result.error_kind == "none"
    assert result.summary == "audit done"
    assert result.files_changed == []


def test_readonly_run_never_writes_files(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(files={"a.py": "x = 2\n"})], tmp_path)
    adapter.run(TASK, cwd, readonly=True, resume=None)
    assert not (cwd / "a.py").exists()


def test_readonly_run_that_would_write_is_refused_as_tool_denied(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(files={"a.py": "x = 2\n"})], tmp_path)
    result = adapter.run(TASK, cwd, readonly=True, resume=None)
    assert result.ok is False
    assert result.error_kind == "tool_denied"
    assert result.files_changed == []
    assert "read-only" in result.summary


def test_readonly_run_cannot_claim_declared_changes(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(files_changed=["a.py"])], tmp_path)
    result = adapter.run(TASK, cwd, readonly=True, resume=None)
    assert result.error_kind == "tool_denied"
    assert result.files_changed == []


def test_readonly_failure_outcome_keeps_its_own_error_and_writes_nothing(
    cwd: Path, tmp_path: Path
) -> None:
    adapter = make([FakeOutcome(kind="rate_limit", files={"a.py": "x"})], tmp_path)
    result = adapter.run(TASK, cwd, readonly=True, resume=None)
    assert result.error_kind == "rate_limit"
    assert not (cwd / "a.py").exists()


def test_the_same_outcome_still_writes_when_not_readonly(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(files={"a.py": "x = 2\n"})], tmp_path)
    result = adapter.run(TASK, cwd, readonly=False, resume=None)
    assert result.files_changed == ["a.py"]
    assert (cwd / "a.py").read_text() == "x = 2\n"


def test_readonly_flag_is_still_recorded_on_the_call(cwd: Path, tmp_path: Path) -> None:
    adapter = make([FakeOutcome(files={"a.py": "x"})], tmp_path)
    adapter.run(TASK, cwd, readonly=True, resume=None)
    assert adapter.calls[0].readonly is True
