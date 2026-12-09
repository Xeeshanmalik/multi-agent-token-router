"""CommandVerifier: outcomes, timeouts, group cleanup, bounded evidence and input safety."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentstack.director import verify as verify_module
from agentstack.director.verify import CommandVerifier


def _verifier(tmp_path: Path) -> CommandVerifier:
    return CommandVerifier(tmp_path / "runs", grace_s=1.0)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_dead(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_passing_command(tmp_path: Path) -> None:
    result = _verifier(tmp_path).run(tmp_path, "echo fine", 30)
    assert (result.passed, result.returncode, result.timed_out) == (True, 0, False)
    assert result.failure_tail == ""
    assert "fine" in (result.raw_path / "output.log").read_text()


def test_failing_command_reports_exit_code_and_tail(tmp_path: Path) -> None:
    result = _verifier(tmp_path).run(tmp_path, "echo boom; exit 3", 30)
    assert (result.passed, result.returncode, result.timed_out) == (False, 3, False)
    assert "boom" in result.failure_tail


def test_compound_commands_work_as_configured(tmp_path: Path) -> None:
    ok = _verifier(tmp_path).run(tmp_path, "true && echo second", 30)
    assert ok.passed
    bad = _verifier(tmp_path).run(tmp_path, "false && echo never", 30)
    assert not bad.passed


def test_runs_in_the_given_directory(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    result = _verifier(tmp_path).run(work, "pwd > where.txt", 30)
    assert result.passed
    assert (work / "where.txt").read_text().strip() == str(work.resolve())


def test_timeout_is_enforced_and_reported(tmp_path: Path) -> None:
    start = time.monotonic()
    result = _verifier(tmp_path).run(tmp_path, "sleep 60", 0.5)
    assert (result.passed, result.returncode, result.timed_out) == (False, None, True)
    assert time.monotonic() - start < 15


def test_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    _verifier(tmp_path).run(tmp_path, f"sleep 60 & echo $! > {pidfile}; wait", 0.7)
    assert _wait_dead(int(pidfile.read_text()))


def test_background_stragglers_do_not_outlive_a_finished_command(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    result = _verifier(tmp_path).run(tmp_path, f"sleep 60 & echo $! > {pidfile}", 30)
    assert result.passed
    assert _wait_dead(int(pidfile.read_text()))


_INTERRUPTED = """
import sys
from pathlib import Path
from agentstack.director.verify import CommandVerifier
base = Path(sys.argv[1])
CommandVerifier(base / "runs", grace_s=1.0).run(base, "sleep 60 & echo $! > pid; wait", 120)
"""


def test_interruption_kills_the_command_group(tmp_path: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-c", _INTERRUPTED, str(tmp_path)])  # noqa: S603
    pidfile = tmp_path / "pid"
    deadline = time.monotonic() + 20
    while not (pidfile.exists() and pidfile.read_text().strip()):
        assert time.monotonic() < deadline, "child never started"
        time.sleep(0.05)
    child = int(pidfile.read_text())
    proc.send_signal(signal.SIGINT)
    assert proc.wait(timeout=30) != 0
    assert _wait_dead(child)


def test_failure_tail_is_capped_to_200_lines(tmp_path: Path) -> None:
    result = _verifier(tmp_path).run(tmp_path, "seq 1 5000; exit 1", 60)
    lines = result.failure_tail.splitlines()
    assert len(lines) == 200
    assert lines[-1] == "5000"
    raw = (result.raw_path / "output.log").read_text().splitlines()
    assert len(raw) == 5000  # the raw log stays complete


def test_failure_tail_is_capped_to_64_kib(tmp_path: Path) -> None:
    command = (
        "i=0; while [ $i -lt 150 ]; do head -c 2000 /dev/zero | tr '\\0' x; echo; "
        "i=$((i+1)); done; exit 1"
    )
    result = _verifier(tmp_path).run(tmp_path, command, 60)
    assert 0 < len(result.failure_tail) <= 65536
    assert len(result.failure_tail.splitlines()) <= 200


def test_secrets_are_redacted_in_log_and_tail(tmp_path: Path) -> None:
    result = _verifier(tmp_path).run(tmp_path, "echo key sk-abcdefghijklmnopqrstuvwx; exit 1", 30)
    assert "abcdefghijklmnop" not in result.failure_tail
    assert "abcdefghijklmnop" not in (result.raw_path / "output.log").read_text()


def test_credentials_are_not_passed_to_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_API_KEY", "hunter2-value")
    monkeypatch.setenv("PLAIN_SETTING", "visible")
    result = _verifier(tmp_path).run(tmp_path, 'echo "[$SOME_API_KEY][$PLAIN_SETTING]"', 30)
    assert "[][visible]" in (result.raw_path / "output.log").read_text()
    assert result.passed


def test_command_is_one_argument_to_sh_and_env_values_are_not_reparsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    real = subprocess.Popen

    def spy(argv: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        seen.append(argv)
        return real(argv, **kwargs)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(verify_module.subprocess, "Popen", spy)
    monkeypatch.setenv("TASK_TEXT", f"x; touch {tmp_path / 'pwned'}")
    result = _verifier(tmp_path).run(tmp_path, 'echo "$TASK_TEXT"', 30)
    assert seen == [["/bin/sh", "-c", 'echo "$TASK_TEXT"']]
    assert result.passed
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("command", ["", "   ", "echo a\0b"])
def test_empty_or_invalid_commands_are_rejected(tmp_path: Path, command: str) -> None:
    with pytest.raises(ValueError, match="approved verify command"):
        _verifier(tmp_path).run(tmp_path, command, 5)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_invalid_timeouts_are_rejected(tmp_path: Path, timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        _verifier(tmp_path).run(tmp_path, "true", timeout)


def test_missing_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        _verifier(tmp_path).run(tmp_path / "nope", "true", 5)
