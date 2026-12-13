"""Cancellation at tool and reservation boundaries cannot continue work or retain holds."""

import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_m3_orchestration_support import build, decision_for, fake

from agentstack.adapters import builtin_local
from agentstack.cancellation import CancelToken, RequestCancelledError, cancellation_scope
from agentstack.contracts import TaskStatus
from agentstack.director.orchestration_types import Clock


def test_builtin_tool_cancellation_stops_a_running_process(tmp_path: Path) -> None:
    token = CancelToken()
    timer = threading.Timer(0.05, token.cancel)
    started = time.monotonic()
    try:
        with cancellation_scope(token):
            timer.start()
            with pytest.raises(RequestCancelledError):
                builtin_local._run_bounded(
                    [sys.executable, "-c", "import time; time.sleep(10)"], tmp_path, None, 100
                )
    finally:
        timer.join()
    assert time.monotonic() - started < 2


def test_cancelled_builtin_tool_never_spawns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancelToken()
    monkeypatch.setattr(
        builtin_local.subprocess, "Popen", lambda *a, **kw: pytest.fail("cancelled tool spawned")
    )
    with cancellation_scope(token):
        token.cancel()
        with pytest.raises(RequestCancelledError):
            builtin_local._run_bounded(["unused"], tmp_path, None, 100)


def test_cancel_between_patch_validation_and_write_preserves_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = "before\n"
    (tmp_path / "a.txt").write_text(original)
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-before\n+after\n"
    token = CancelToken()
    popen = subprocess.Popen
    calls: list[list[str]] = []

    def finish_check(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        calls.append(argv)
        proc = popen(argv, **kwargs)
        proc.wait(timeout=5)
        token.cancel()
        return proc

    monkeypatch.setattr(builtin_local.subprocess, "Popen", finish_check)
    with cancellation_scope(token), pytest.raises(RequestCancelledError):
        builtin_local.apply_patch(tmp_path, patch)
    assert len(calls) == 1
    assert "--check" in calls[0]
    assert (tmp_path / "a.txt").read_text() == original


@pytest.mark.parametrize("cancel_at", [1, 2])
def test_predispatch_cancellation_settles_reservation_as_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel_at: int
) -> None:
    adapter = fake(tmp_path, "codex", 2)
    harness = build(tmp_path, {("codex", 2): adapter}, decision_for("codex", 2))
    remaining = Clock.remaining
    token = CancelToken()
    checks = 0

    def cancel_after_reservation(clock: Clock) -> float:
        nonlocal checks
        if harness.budget.tickets:
            checks += 1
            if checks == cancel_at:
                token.cancel()
        return remaining(clock)

    monkeypatch.setattr(Clock, "remaining", cancel_after_reservation)
    with cancellation_scope(token), pytest.raises(RequestCancelledError):
        harness.run()
    assert len(harness.budget.tickets) == 1
    assert [(result, started) for _, result, started in harness.budget.settlements] == [
        (None, False)
    ]
    assert adapter.calls == []
    record = harness.tasks.get("t1")
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("cancelled")
