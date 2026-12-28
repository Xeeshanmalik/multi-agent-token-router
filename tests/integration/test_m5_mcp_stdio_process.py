"""Real pipe framing and coordinator-style SIGTERM cleanup over a fake stdio service."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

_SCRIPT = """
import signal
import sys
import time
from pathlib import Path
from agentstack.contracts import SurfaceResponse
from agentstack.surfaces.mcp import serve_stdio

def interrupted(signum, frame):
    raise KeyboardInterrupt
signal.signal(signal.SIGTERM, interrupted)
class Service:
    def call(self, request, *, approve, progress):
        if request.task == 'wait':
            sys.stderr.write('started\\n')
            sys.stderr.flush()
            try:
                while True:
                    time.sleep(0.05)
            finally:
                Path(sys.argv[1]).write_text('closed')
        return SurfaceResponse(ok=True, message='fake task done')
serve_stdio(Service())
"""


def _process(marker: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - fixed fake-service script and temp marker argv
        [sys.executable, "-c", _SCRIPT, str(marker)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")},
    )


def _initialize(proc: subprocess.Popen[str]) -> None:
    assert proc.stdin is not None
    assert proc.stdout is not None
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "fake-process", "version": "1"},
        },
    }
    proc.stdin.write(json.dumps(initialize) + "\n")
    proc.stdin.flush()
    assert json.loads(proc.stdout.readline())["result"]["protocolVersion"] == "2025-11-25"
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()


def test_real_pipe_discovery_and_tool_call_contain_protocol_json_only(tmp_path: Path) -> None:
    proc = _process(tmp_path / "marker")
    try:
        _initialize(proc)
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        assert len(json.loads(proc.stdout.readline())["result"]["tools"]) == 6
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "delegate", "arguments": {"task": "fake task"}},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        assert reply["result"]["structuredContent"]["message"] == "fake task done"
        proc.stdin.close()
        proc.stdin = None
        output, error = proc.communicate(timeout=3)
        assert proc.returncode == 0
        assert output == ""
        assert error == ""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_sigterm_during_call_unwinds_fake_service_cleanup(tmp_path: Path) -> None:
    marker = tmp_path / "cleanup"
    proc = _process(marker)
    try:
        _initialize(proc)
        assert proc.stdin is not None
        assert proc.stderr is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "delegate", "arguments": {"task": "wait"}},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        assert proc.stderr.readline() == "started\n"
        proc.send_signal(signal.SIGTERM)
        _, error = proc.communicate(timeout=3)
        assert proc.returncode == 0
        assert marker.read_text() == "closed"
        assert error == ""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
