"""Tests for the Claude Code adapter (stub binary + synthetic fixtures; no real calls)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentstack.adapters.claude_code import ClaudeCodeAdapter
from agentstack.config import ClaudeAgent
from agentstack.contracts import Adapter, AgentResult, TaskSpec

FIXTURES = Path(__file__).parents[1] / "fixtures" / "cli_outputs" / "claude"
TASK = TaskSpec(id="t1", text="fix it", max_usd=0.5, timeout_s=30)


def _stub(tmp_path: Path) -> Path:
    """A fake `claude`: prints $STUB_STDOUT's file, exits $STUB_RC, records argv."""
    script = tmp_path / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "open(os.environ['STUB_ARGV'], 'w').write(json.dumps(sys.argv[1:]))\n"
        "sys.stdout.write(open(os.environ['STUB_STDOUT']).read())\n"
        "sys.stderr.write(os.environ.get('STUB_STDERR', ''))\n"
        "sys.exit(int(os.environ.get('STUB_RC', '0')))\n"
    )
    script.chmod(0o755)
    return script


def _adapter(tmp_path: Path, **kw: object) -> ClaudeCodeAdapter:
    return ClaudeCodeAdapter(
        ClaudeAgent(),
        tmp_path / "runs",
        binary=str(_stub(tmp_path)),
        **kw,  # type: ignore[arg-type]
    )


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture: str, rc: int = 0, **kw: object
) -> tuple[AgentResult, list[str]]:
    monkeypatch.setenv("STUB_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("STUB_STDOUT", str(FIXTURES / fixture))
    monkeypatch.setenv("STUB_RC", str(rc))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)  # noqa: S607
    (cwd / "a.py").write_text("x")
    readonly = bool(kw.pop("readonly", False))
    result = _adapter(tmp_path, **kw).run(TASK, cwd, readonly=readonly, resume=None)
    return result, json.loads((tmp_path / "argv.json").read_text())


def test_satisfies_adapter_protocol(tmp_path: Path) -> None:
    assert isinstance(_adapter(tmp_path), Adapter)


def test_readonly_maps_to_plan_mode_and_read_tools(tmp_path: Path) -> None:
    argv = _adapter(tmp_path).build_argv(TASK, readonly=True, resume=None)
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"


def test_write_mode_follows_config_and_never_goes_dangerous(tmp_path: Path) -> None:
    argv = _adapter(tmp_path).build_argv(TASK, readonly=False, resume=None)
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.5"
    assert not any(a.startswith("--dangerously") for a in argv)
    assert "--bare" not in argv


def test_untrusted_repo_adds_bare_and_resume_is_passed(tmp_path: Path) -> None:
    argv = _adapter(tmp_path, trusted=False).build_argv(TASK, readonly=False, resume="sess-9")
    assert "--bare" in argv
    assert argv[argv.index("--resume") + 1] == "sess-9"


def test_success_fixture_parses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "synthetic_success.json")
    assert result.ok
    assert result.error_kind == "none"
    assert result.summary == "Added the helper."
    assert result.session_id == "11111111-2222-3333-4444-555555555555"
    assert result.cost_usd == pytest.approx(0.0123)
    assert (result.tokens_in, result.tokens_out) == (1420, 80)
    assert result.files_changed == ["a.py"]
    assert (result.raw_path / "stdout.txt").is_file()


def test_fenced_json_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "synthetic_fenced.json")
    assert result.ok
    assert result.summary == "Half done."


def test_rate_limit_error_is_classified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "synthetic_rate_limit.json", rc=1)
    assert not result.ok
    assert result.error_kind == "rate_limit"


def test_unparseable_output_is_schema_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "junk.txt").write_text("not json")
    monkeypatch.setenv("STUB_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("STUB_STDOUT", str(tmp_path / "junk.txt"))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    result = _adapter(tmp_path).run(TASK, cwd, readonly=False, resume=None)
    assert not result.ok
    assert result.error_kind == "schema"


def test_timeout_is_classified(tmp_path: Path) -> None:
    script = tmp_path / "claude"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
    script.chmod(0o755)
    adapter = ClaudeCodeAdapter(ClaudeAgent(), tmp_path / "runs", binary=str(script))
    cwd = tmp_path / "wt"
    cwd.mkdir()
    short = TaskSpec(id="t2", text="x", timeout_s=0.5)
    assert adapter.run(short, cwd, readonly=True, resume=None).error_kind == "timeout"


def test_available_false_when_binary_missing(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(ClaudeAgent(), tmp_path, binary="no-such-claude-xyz")
    assert adapter.available() is False


def test_real_budget_exhausted_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "real_error_budget_exhausted.json", rc=1)
    assert not result.ok
    assert result.error_kind == "crash"
    assert "maximum budget" in result.summary
    assert (result.tokens_in, result.tokens_out) == (25273, 122)  # from modelUsage, not usage
    assert result.cost_usd == pytest.approx(0.204616)
    assert result.session_id == "c093b04e-aa30-433a-b160-da81e87ecfe9"


def test_real_success_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _run(tmp_path, monkeypatch, "real_success.json")
    assert result.ok
    assert result.error_kind == "none"
    assert result.summary == "ok"
    assert result.session_id == "cdfe763d-7847-4a90-9b42-a3b30d0192cf"
    assert (result.tokens_in, result.tokens_out) == (23279, 122)
    assert result.cost_usd == pytest.approx(0.0784344)
