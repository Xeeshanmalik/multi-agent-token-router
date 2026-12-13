"""`CommandVerifier`: run the integrator-approved verify command with hard limits.

The command string comes only from the caller's argument (the coordinator's approved
configuration) and is passed to `/bin/sh -c` as ONE argument; task text is never interpolated.
The child runs in its own process group with credentials stripped from its environment. On
timeout, interruption or exit, the whole group is cleaned up (SIGINT, SIGTERM, SIGKILL).
"""

import contextlib
import math
import os
import re
import signal
import subprocess
import time
import uuid
from pathlib import Path

from agentstack.cancellation import check_cancelled, current_cancellation
from agentstack.contracts import VerifyResult
from agentstack.director.verify_output import OutputCapture

_SECRET_NAME = re.compile(r"(?i)api[_-]?key|access[_-]?key|token|secret|passw|credential")


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _signal_group(proc: subprocess.Popen[bytes], sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


def _group_gone(proc: subprocess.Popen[bytes], wait_s: float) -> bool:
    """Reap the leader, then wait up to `wait_s` for every group member to disappear."""
    deadline = time.monotonic() + wait_s
    while True:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _stop_group(proc: subprocess.Popen[bytes], grace_s: float, first: signal.Signals) -> None:
    """Signal the group (`first`, then SIGTERM, then SIGKILL) until no member remains."""
    for sig in dict.fromkeys((first, signal.SIGTERM, signal.SIGKILL)):
        _signal_group(proc, sig)
        if _group_gone(proc, grace_s):
            return


class CommandVerifier:
    """Satisfies `contracts.Verifier`. Raw logs go to `<runs_dir>/verify/<run>/output.log`."""

    def __init__(self, runs_dir: Path, grace_s: float = 3.0) -> None:
        self._runs_dir = runs_dir
        self._grace_s = grace_s

    def run(self, cwd: Path, approved_command: str, timeout_s: float) -> VerifyResult:
        """Run the command in `cwd`; never raises for a failing or timed-out command."""
        if not approved_command.strip() or "\0" in approved_command:
            raise ValueError("approved verify command is empty or invalid")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("verification needs a positive, finite timeout")
        if not cwd.is_dir():
            raise ValueError(f"verification directory does not exist: {cwd}")
        check_cancelled()
        log_dir = self._runs_dir / "verify" / f"{int(time.time())}-{uuid.uuid4().hex[:8]}"
        log_dir.mkdir(parents=True)
        started = time.monotonic()
        proc = subprocess.Popen(  # noqa: S603 - the approved command is one argv element
            ["/bin/sh", "-c", approved_command],
            cwd=cwd,
            env=_clean_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        assert proc.stdout is not None  # noqa: S101 - PIPE was requested
        capture = OutputCapture(proc.stdout, log_dir / "output.log")
        capture.start()
        timed_out = False
        try:
            if current_cancellation() is None:
                proc.wait(timeout=timeout_s)
            else:
                while True:
                    check_cancelled()
                    remaining = started + timeout_s - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(proc.args, timeout_s)
                    try:
                        proc.wait(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= started + timeout_s:
                            raise
        except subprocess.TimeoutExpired:
            timed_out = True
            _stop_group(proc, self._grace_s, signal.SIGINT)
        except BaseException:
            _stop_group(proc, self._grace_s, signal.SIGINT)
            capture.join(timeout=self._grace_s)
            raise
        else:
            _stop_group(proc, 0.2, signal.SIGTERM)  # no stragglers may outlive the command
        capture.join(timeout=self._grace_s + 2)
        proc.stdout.close()
        passed = not timed_out and proc.returncode == 0
        return VerifyResult(
            passed=passed,
            returncode=None if timed_out else proc.returncode,
            timed_out=timed_out,
            duration_s=time.monotonic() - started,
            raw_path=log_dir,
            failure_tail="" if passed else capture.tail(),
        )
