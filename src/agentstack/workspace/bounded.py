"""Bounded process capture for safe Git inventory/configuration, without shell execution."""

import contextlib
import os
import selectors
import signal
import subprocess
import time
from pathlib import Path

from agentstack.workspace.errors import WorkspaceError


def capture(
    argv: list[str], cwd: Path, env: dict[str, str], timeout_s: float, limit: int
) -> subprocess.CompletedProcess[bytes]:
    """Read at most limit bytes across both streams; always reap the process group."""
    deadline = time.monotonic() + timeout_s
    if timeout_s <= 0 or limit <= 0:
        raise WorkspaceError("invalid bounded Git capture budget")
    proc = subprocess.Popen(  # noqa: S603 - caller supplies fixed Git argv
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    buffers = [bytearray(), bytearray()]
    try:
        assert proc.stdout is not None  # noqa: S101
        assert proc.stderr is not None  # noqa: S101
        with selectors.DefaultSelector() as selector:
            for n, stream in enumerate((proc.stdout, proc.stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, n)
            total = 0
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorkspaceError("Git capture deadline reached")
                for key, _ in selector.select(min(remaining, 0.05)):
                    chunk = os.read(key.fd, min(65536, limit - total + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    total += len(chunk)
                    if total > limit:
                        raise WorkspaceError("Git output exceeds capture limit")
                    buffers[key.data].extend(chunk)
            code = proc.wait(timeout=max(0.001, deadline - time.monotonic()))
        return subprocess.CompletedProcess(argv, code, bytes(buffers[0]), bytes(buffers[1]))
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError("Git capture deadline reached") from exc
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        proc.wait()
