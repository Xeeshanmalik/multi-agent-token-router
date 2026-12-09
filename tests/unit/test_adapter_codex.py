"""Tests for the Codex adapter (stub binary + synthetic fixtures; no real calls)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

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
        "if os.environ.get('STUB_LAST') and '-o' in a:\n"
        "    open(a[a.index('-o') + 1], 'w').write(open(os.environ['STUB_LAST']).read())\n"
        "sys.stdout.write(open(os.environ['STUB_STDOUT']).read())\n"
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
