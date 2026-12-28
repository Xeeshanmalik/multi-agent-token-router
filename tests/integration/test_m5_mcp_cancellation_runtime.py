"""Client cancellation/EOF traverse the real guarded runtime and native process-group cleanup."""

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from test_m3_director_support import init_repo
from test_m5_mcp_runtime import _Client, _frames, _Responses

from agentstack.adapters._common import run_process
from agentstack.adapters.fake import FakeAdapter
from agentstack.config import Config
from agentstack.contracts import AgentResult, TaskRecord, TaskSpec, TaskStatus
from agentstack.director.runtime import Approval, Runtime, build_runtime
from agentstack.surfaces.mcp import serve_stdio
from agentstack.surfaces.service import RuntimeSurfaceService
from agentstack.workspace.state import JsonTaskStore

_SCRIPT = """
import os
import subprocess
import sys
import time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])
try:
    Path(sys.argv[1]).write_text(str(os.getpid()) + '\\n' + str(child.pid))
    time.sleep(10)
finally:
    child.wait(timeout=2)
"""


class WaitingAdapter(FakeAdapter):
    """Run a local test process through the same native boundary used by real CLI adapters."""

    def __init__(self, marker: Path) -> None:
        super().__init__(runs_dir=marker.parent / "runs")
        self.marker = marker
        self.cleaned = False

    def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
        try:
            run_process([sys.executable, "-c", _SCRIPT, str(self.marker)], cwd, 10, grace_s=0.5)
        finally:
            self.cleaned = True
        return super().run(task, cwd, readonly, resume)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("signal", ["cancel", "eof"])
def test_active_lifetime_signal_cleans_native_group_and_retains_failed_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal: str
) -> None:
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setattr("agentstack.surfaces.service.load_config", lambda repo: Config())
    marker = tmp_path / "pids"
    adapter = WaitingAdapter(marker)

    def factory(
        root: Path, config: Config, approve: Approval, progress: Callable[[TaskRecord], None]
    ) -> Runtime:
        return build_runtime(
            root,
            config,
            approve,
            adapters={("local", 1): adapter},
            db_path=tmp_path / "db",
            progress=progress,
        )

    service = RuntimeSurfaceService(repo, channel="mcp", runtime_factory=factory)
    request = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "delegate",
            "arguments": {"task": "review README.md", "agent": "local", "readonly": True},
        },
    }
    source = _Client(_frames(request))
    output = _Responses(source)
    failures: list[BaseException] = []

    def client() -> None:
        try:
            deadline = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.005)
            assert marker.exists()
            if signal == "cancel":
                source.queue.put(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/cancelled",
                            "params": {"requestId": 2},
                        }
                    )
                    + "\n"
                )
            else:
                source.queue.put("")
        except BaseException as exc:
            failures.append(exc)
            source.queue.put("")

    client_thread = threading.Thread(target=client)
    client_thread.start()
    started = time.monotonic()
    try:
        serve_stdio(service, input=source, output=output)
    finally:
        source.queue.put("")
        client_thread.join(timeout=3)
    assert failures == []
    assert not client_thread.is_alive()
    assert time.monotonic() - started < 3
    assert adapter.cleaned is True
    record = JsonTaskStore(repo).list()[0]
    assert record.status is TaskStatus.FAILED
    assert record.stop_reason is not None
    assert record.stop_reason.startswith("cancelled")
    processes = [int(line) for line in marker.read_text().splitlines()]
    assert len(processes) == 2
    assert all(not _alive(pid) for pid in processes)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    tool_replies = [reply for reply in replies if reply.get("id") == 2]
    if signal == "cancel":
        assert tool_replies[0]["result"]["isError"] is True
    else:
        assert tool_replies == []
