"""Tests for the Codex adapter (stub binary + synthetic fixtures; no real calls)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentstack.adapters import codex
from agentstack.adapters.codex import CodexAdapter, parse_events
from agentstack.config import CodexAgent
from agentstack.contracts import Adapter, AgentResult, TaskSpec

FIXTURES = Path(__file__).parents[1] / "fixtures" / "cli_outputs" / "codex"
TASK = TaskSpec(id="t1", text="fix it", timeout_s=30)


def _stub(tmp_path: Path) -> Path:
    """A fake `codex`: prints $STUB_STDOUT's file, writes $STUB_LAST to the -o path."""
    script = tmp_path / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "a = sys.argv[1:]\n"
        "open(os.environ['STUB_ARGV'], 'w').write(json.dumps(a))\n"
        "json.load(open(a[a.index('--output-schema') + 1]))\n"
        "if os.environ.get('STUB_LAST') and '-o' in a:\n"
        "    open(a[a.index('-o') + 1], 'w').write(open(os.environ['STUB_LAST']).read())\n"
        "sys.stdout.write(open(os.environ['STUB_STDOUT']).read())\n"
        "sys.stderr.write(os.environ.get('STUB_STDERR', ''))\n"
        "sys.stdout.flush()\n"
        "sys.exit(int(os.environ.get('STUB_RC', '0')))\n"
    )
    script.chmod(0o755)
    return script


def _adapter(tmp_path: Path) -> CodexAdapter:
    return CodexAdapter(CodexAgent(), tmp_path / "runs", binary=str(_stub(tmp_path)))


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: str, last: str | None, rc: int = 0
) -> tuple[AgentResult, list[str]]:
    monkeypatch.setenv("STUB_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("STUB_STDOUT", str(FIXTURES / events))
    monkeypatch.setenv("STUB_RC", str(rc))
    if last:
        monkeypatch.setenv("STUB_LAST", str(FIXTURES / last))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)  # noqa: S607
    result = _adapter(tmp_path).run(TASK, cwd, readonly=False, resume=None)
    return result, json.loads((tmp_path / "argv.json").read_text())


def test_satisfies_adapter_protocol(tmp_path: Path) -> None:
    assert isinstance(_adapter(tmp_path), Adapter)


def test_readonly_maps_to_read_only_sandbox(tmp_path: Path) -> None:
    argv = _adapter(tmp_path).build_argv(TASK, True, None, tmp_path / "s", tmp_path / "m")
    assert argv[argv.index("-s") + 1] == "read-only"


def test_write_mode_uses_config_sandbox_and_no_dangerous_flags(tmp_path: Path) -> None:
    argv = _adapter(tmp_path).build_argv(TASK, False, None, tmp_path / "s", tmp_path / "m")
    assert argv[argv.index("-s") + 1] == "workspace-write"
    assert 'approval_policy="never"' in argv
    assert "--json" in argv
    assert not any(a.startswith("--dangerously") for a in argv)


def test_resume_uses_exec_resume_with_sandbox_override(tmp_path: Path) -> None:
    argv = _adapter(tmp_path).build_argv(TASK, True, "sess-1", tmp_path / "s", tmp_path / "m")
    assert argv[1:3] == ["exec", "resume"]
    assert "-s" not in argv
    assert 'sandbox_mode="read-only"' in argv
    assert argv[-2] == "sess-1"


def test_parse_events_sums_usage_and_reads_thread_id() -> None:
    ev = parse_events((FIXTURES / "synthetic_success.jsonl").read_text())
    assert ev.session_id == "019aaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert (ev.tokens_in, ev.tokens_out, ev.cached_in) == (2000, 150, 1500)


def test_success_prefers_output_last_message_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _run(
        tmp_path, monkeypatch, "synthetic_success.jsonl", "synthetic_last_message.json"
    )
    assert result.ok
    assert result.summary == "Fixed the parser."
    assert result.session_id == "019aaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert (result.tokens_in, result.tokens_out) == (2000, 150)
    assert result.cost_usd is None  # no price known: never invented


def test_turn_failed_rate_limit_is_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _run(tmp_path, monkeypatch, "synthetic_turn_failed.jsonl", None, rc=1)
    assert not result.ok
    assert result.error_kind == "rate_limit"


def test_missing_final_message_is_schema_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "events.jsonl").write_text('{"type":"turn.started"}\n')
    monkeypatch.setenv("STUB_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("STUB_STDOUT", str(tmp_path / "events.jsonl"))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    result = _adapter(tmp_path).run(TASK, cwd, readonly=False, resume=None)
    assert not result.ok
    assert result.error_kind == "schema"


def test_timeout_is_classified(tmp_path: Path) -> None:
    script = tmp_path / "codex"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
    script.chmod(0o755)
    adapter = CodexAdapter(CodexAgent(), tmp_path / "runs", binary=str(script))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    short = TaskSpec(id="t2", text="x", timeout_s=0.5)
    assert adapter.run(short, cwd, readonly=True, resume=None).error_kind == "timeout"


def test_real_success_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "real_success.jsonl", "real_last_message.json")
    assert result.ok
    assert result.summary == "ok"
    assert result.session_id == "01a25960-7e8b-7052-9356-4522d2e16611"
    assert (result.tokens_in, result.tokens_out) == (17583, 27)


def test_relative_runs_dir_works_from_different_task_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orchestrator = tmp_path / "orchestrator"
    orchestrator.mkdir()
    monkeypatch.chdir(orchestrator)
    monkeypatch.setenv("STUB_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("STUB_STDOUT", str(FIXTURES / "synthetic_success.jsonl"))
    monkeypatch.setenv("STUB_LAST", str(FIXTURES / "synthetic_last_message.json"))
    cwd = tmp_path / "task-worktree"
    cwd.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)  # noqa: S607
    adapter = CodexAdapter(CodexAgent(), Path(".agentstack/runs"), binary=str(_stub(tmp_path)))

    result = adapter.run(TASK, cwd, readonly=False, resume=None)

    assert result.ok
    assert result.raw_path == orchestrator / ".agentstack/runs/t1/1"
    argv = json.loads((tmp_path / "argv.json").read_text())
    assert Path(argv[argv.index("--output-schema") + 1]).is_absolute()
    assert Path(argv[argv.index("-o") + 1]) == result.raw_path / "last_message.txt"
    assert (result.raw_path / "last_message.txt").is_file()
    assert not (cwd / ".agentstack").exists()


@pytest.mark.parametrize("rc", [0, 1])
def test_final_message_artifact_is_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rc: int
) -> None:
    sensitive = "sk-" + "x" * 24
    message = {"status": "done", "summary": sensitive, "files_changed": [], "followups": []}
    source = tmp_path / "last.json"
    source.write_text(json.dumps(message))
    monkeypatch.setenv("STUB_LAST", str(source))

    result, _ = _run(tmp_path, monkeypatch, "synthetic_success.jsonl", None, rc=rc)

    assert sensitive not in result.summary
    assert "[REDACTED]" in result.summary
    assert json.loads((result.raw_path / "last_message.txt").read_text())["summary"] == "[REDACTED]"


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_final_message_artifact_is_redacted_when_runner_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    sensitive = "sk-" + "x" * 24

    def interrupted(argv: list[str], cwd: Path, timeout_s: float) -> None:
        Path(argv[argv.index("-o") + 1]).write_text(sensitive)
        raise error()

    monkeypatch.setattr(codex.common, "run_process", interrupted)
    adapter = _adapter(tmp_path)
    with pytest.raises(error):
        adapter.run(TASK, tmp_path, readonly=True, resume=None)
    assert (tmp_path / "runs/t1/1/last_message.txt").read_text() == "[REDACTED]"


def test_failure_summary_includes_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STUB_STDERR", "permission denied: cannot open task directory")
    result, _ = _run(tmp_path, monkeypatch, "synthetic_success.jsonl", None, rc=1)
    assert result.error_kind == "tool_denied"
    assert "cannot open task directory" in result.summary


def test_failure_summary_includes_event_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _run(tmp_path, monkeypatch, "synthetic_turn_failed.jsonl", None, rc=1)
    assert "rate limit" in result.summary.lower()


def test_timeout_summary_names_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        codex.common,
        "run_process",
        lambda *args: codex.common.ProcessOutput(-2, "", "", 30, timed_out=True),
    )
    result = _adapter(tmp_path).run(TASK, tmp_path, readonly=True, resume=None)
    assert result.error_kind == "timeout"
    assert "timed out" in result.summary


def test_missing_binary_produces_failure_diagnostic(tmp_path: Path) -> None:
    adapter = CodexAdapter(CodexAgent(), tmp_path / "runs", binary="no-such-codex-xyz")
    result = adapter.run(TASK, tmp_path, readonly=True, resume=None)
    assert result.error_kind == "crash"
    assert "no-such-codex-xyz" in result.summary


def test_availability_false_when_binary_missing(tmp_path: Path) -> None:
    adapter = CodexAdapter(CodexAgent(), tmp_path, binary="no-such-codex-xyz")
    assert not adapter.available()


@pytest.mark.parametrize("rc", [0, 1])
def test_availability_follows_login_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rc: int
) -> None:
    monkeypatch.setattr(codex.shutil, "which", lambda _: "/bin/codex")
    monkeypatch.setattr(
        codex.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], rc)
    )
    assert _adapter(tmp_path).available() is (rc == 0)


@pytest.mark.parametrize(
    "error", [OSError("status unavailable"), subprocess.TimeoutExpired("codex login status", 30)]
)
def test_availability_false_when_status_probe_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(codex.shutil, "which", lambda _: "/bin/codex")

    def unavailable(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(codex.subprocess, "run", unavailable)
    assert not _adapter(tmp_path).available()
