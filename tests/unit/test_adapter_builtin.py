"""Built-in local worker: path confinement, patching and the tool loop (MockTransport only)."""

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agentstack.adapters import builtin_local
from agentstack.adapters.builtin_local import (
    BuiltinLocalAdapter,
    ToolDeadlineError,
    ToolError,
    apply_patch,
    read_file,
    resolve_inside,
    search,
)
from agentstack.backends.base import BackendBase
from agentstack.contracts import Adapter, TaskSpec
from agentstack.llm.local_client import ChatResult, DeadlineExceededError, LocalClient

TASK = TaskSpec(id="b1", text="change x to 2")
PATCH = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S603, S607
    (path / "a.py").write_text("x = 1\n")
    (tmp_path / "outside.txt").write_text("secret")
    return path


def test_resolve_refuses_parent_traversal(repo: Path) -> None:
    with pytest.raises(ToolError, match="outside"):
        resolve_inside(repo, "../outside.txt")


def test_resolve_refuses_absolute_path_outside(repo: Path) -> None:
    with pytest.raises(ToolError, match="outside"):
        resolve_inside(repo, str(repo.parent / "outside.txt"))


def test_resolve_refuses_symlink_escape(repo: Path) -> None:
    (repo / "link").symlink_to(repo.parent / "outside.txt")
    with pytest.raises(ToolError, match="outside"):
        read_file(repo, "link")


def test_resolve_refuses_git_dir(repo: Path) -> None:
    with pytest.raises(ToolError, match="not allowed"):
        read_file(repo, ".git/config")


def test_read_file_numbers_lines(repo: Path) -> None:
    assert read_file(repo, "a.py") == "1: x = 1"


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
def test_search_finds_match(repo: Path) -> None:
    assert "a.py:1:x = 1" in search(repo, "x = 1")


def test_search_refuses_path_outside(repo: Path) -> None:
    with pytest.raises(ToolError, match="outside"):
        search(repo, "secret", "..")


def test_apply_patch_applies_valid_diff(repo: Path) -> None:
    apply_patch(repo, PATCH)
    assert (repo / "a.py").read_text() == "x = 2\n"


def test_apply_patch_check_failure_leaves_file_untouched(repo: Path) -> None:
    bad = PATCH.replace("-x = 1", "-x = 9")
    with pytest.raises(ToolError, match="git apply failed"):
        apply_patch(repo, bad)
    assert (repo / "a.py").read_text() == "x = 1\n"


def test_apply_patch_refuses_outside_path(repo: Path) -> None:
    evil = "--- a/../outside.txt\n+++ b/../outside.txt\n@@ -1 +1 @@\n-secret\n+pwned\n"
    with pytest.raises(ToolError, match="outside"):
        apply_patch(repo, evil)
    assert (repo.parent / "outside.txt").read_text() == "secret"


def test_apply_patch_refuses_symlink_creation(repo: Path) -> None:
    patch = (
        "diff --git a/l b/l\nnew file mode 120000\n--- /dev/null\n"
        "+++ b/l\n@@ -0,0 +1 @@\n+/etc/passwd\n"
    )
    with pytest.raises(ToolError, match="symlink"):
        apply_patch(repo, patch)


def _sse(text: str, tokens: tuple[int, int] = (10, 5)) -> httpx.Response:
    chunks = [
        {"choices": [{"delta": {"content": text}, "finish_reason": None}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
        },
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def action_text(tool: str, **fields: Any) -> str:
    """One model action as JSON, with every unused field left empty."""
    base: dict[str, Any] = {
        "tool": tool,
        "path": "",
        "start": 0,
        "end": 0,
        "pattern": "",
        "patch": "",
        "status": "done",
        "summary": "",
        "files_changed": [],
        "followups": [],
    }
    return json.dumps({**base, **fields})


def act(tool: str, **fields: Any) -> httpx.Response:
    """A model turn as an SSE response."""
    return _sse(action_text(tool, **fields))


def make_adapter(
    repo: Path, replies: list[httpx.Response], seen: list[Any], healthy: bool = True
) -> BuiltinLocalAdapter:
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return queue.pop(0)

    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "m",
        lambda effort: {"reasoning_effort": effort},
        transport=httpx.MockTransport(handler),
        retries=0,
        sleep=lambda _s: None,
    )
    return BuiltinLocalAdapter(client, lambda: healthy, runs_dir=repo.parent / "runs")


def test_satisfies_adapter_protocol(repo: Path) -> None:
    assert isinstance(make_adapter(repo, [], []), Adapter)


def test_available_delegates_to_health_check(repo: Path) -> None:
    assert make_adapter(repo, [], [], healthy=True).available()
    assert not make_adapter(repo, [], [], healthy=False).available()


def test_from_backend_builds_a_client(repo: Path) -> None:
    backend = SimpleNamespace(
        endpoint=lambda: "http://127.0.0.1:8000/v1",
        model_id=lambda: "qwen-test",
        reasoning_params=lambda effort: {"reasoning_effort": effort},
        health=lambda: True,
    )
    adapter = BuiltinLocalAdapter.from_backend(cast(BackendBase, backend), runs_dir=repo.parent)
    assert adapter.available()


def test_tool_loop_patches_and_finishes(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(
        repo,
        [
            act("read_file", path="a.py"),
            act("apply_patch", patch=PATCH),
            act("finish", summary="set x to 2"),
        ],
        seen,
    )
    result = adapter.run(TASK, repo, readonly=False, resume=None)
    assert result.ok
    assert result.summary == "set x to 2"
    assert result.files_changed == ["a.py"]
    assert (result.tokens_in, result.tokens_out) == (30, 15)
    assert (repo / "a.py").read_text() == "x = 2\n"
    assert seen[0]["reasoning_effort"] == "low"
    assert seen[0]["response_format"]["json_schema"]["schema"]["properties"]["tool"]["enum"]


def test_tool_results_are_fed_back_as_user_messages(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(repo, [act("read_file", path="a.py"), act("finish", summary="s")], seen)
    adapter.run(TASK, repo, readonly=True, resume=None)
    last = seen[1]["messages"][-1]
    assert last["role"] == "user"
    assert "1: x = 1" in last["content"]


def test_out_of_dir_tool_call_returns_error_to_model(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(
        repo,
        [
            act("read_file", path="../outside.txt"),
            act("finish", status="failed", summary="blocked"),
        ],
        seen,
    )
    result = adapter.run(TASK, repo, readonly=False, resume=None)
    content = seen[1]["messages"][-1]["content"]
    assert "outside the task directory" in content
    assert "secret" not in content
    assert not result.ok


def test_readonly_schema_omits_apply_patch_and_refuses_it(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(
        repo, [act("apply_patch", patch=PATCH), act("finish", summary="gave up")], seen
    )
    adapter.run(TASK, repo, readonly=True, resume=None)
    enum = seen[0]["response_format"]["json_schema"]["schema"]["properties"]["tool"]["enum"]
    assert "apply_patch" not in enum
    assert "Invalid action" in seen[1]["messages"][-1]["content"]
    assert (repo / "a.py").read_text() == "x = 1\n"


def test_invalid_json_gets_a_corrective_message_and_the_loop_continues(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(repo, [_sse("not json"), act("finish", summary="ok")], seen)
    assert adapter.run(TASK, repo, readonly=True, resume=None).ok
    assert "Invalid action" in seen[1]["messages"][-1]["content"]


def test_rate_limit_and_server_down_are_classified(repo: Path) -> None:
    limited = make_adapter(repo, [httpx.Response(429)], [])
    assert limited.run(TASK, repo, False, None).error_kind == "rate_limit"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "m",
        lambda effort: {},
        transport=httpx.MockTransport(boom),
        retries=0,
    )
    down = BuiltinLocalAdapter(client, lambda: False, runs_dir=repo.parent / "runs")
    assert down.run(TASK, repo, False, None).error_kind == "crash"


def test_turn_cap_stops_the_loop(repo: Path) -> None:
    replies = [act("read_file", path="a.py") for _ in range(3)]
    adapter = make_adapter(repo, replies, [])
    adapter._max_turns = 3
    result = adapter.run(TASK, repo, readonly=True, resume=None)
    assert result.error_kind == "crash"
    assert "turns" in result.summary


def test_deadline_stops_before_calling_the_model(repo: Path) -> None:
    seen: list[Any] = []
    adapter = make_adapter(repo, [], seen)
    task = TaskSpec(id="b1", text="x", timeout_s=1e-9)
    assert adapter.run(task, repo, False, None).error_kind == "timeout"
    assert seen == []


# -- bounded reads and processes ----------------------------------------------------------------


def test_read_file_output_is_capped_with_a_continue_hint(repo: Path) -> None:
    (repo / "big.txt").write_text("\n".join(f"line {i}" for i in range(5000)) + "\n")
    out = read_file(repo, "big.txt")
    assert len(out) < builtin_local._MAX_TOOL_OUTPUT + 200
    assert "[truncated: call read_file again with start=" in out
    next_line = int(out.rsplit("start=", 1)[1].rstrip("]"))
    resumed = read_file(repo, "big.txt", next_line, next_line)
    assert resumed == f"{next_line}: line {next_line - 1}"


def test_read_file_clips_an_overlong_line(repo: Path) -> None:
    (repo / "wide.txt").write_text("x" * 50_000 + "\n")
    assert len(read_file(repo, "wide.txt")) < builtin_local._MAX_LINE_CHARS + 20


def test_read_file_refuses_binary_files(repo: Path) -> None:
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02" * 100)
    with pytest.raises(ToolError, match="binary"):
        read_file(repo, "blob.bin")


def test_read_file_scan_is_bounded_and_says_so(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builtin_local, "_MAX_SCAN_BYTES", 200)
    (repo / "long.txt").write_text("\n".join(f"row {i}" for i in range(500)) + "\n")
    out = read_file(repo, "long.txt")
    assert "later lines are not readable" in out
    assert "row 499" not in out


def test_read_file_past_the_end_is_empty(repo: Path) -> None:
    assert read_file(repo, "a.py", 50, 60) == ""


def test_read_file_refuses_a_fifo_instead_of_blocking(repo: Path) -> None:
    os.mkfifo(repo / "pipe")
    with pytest.raises(ToolError, match="not a file"):
        read_file(repo, "pipe")


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
def test_search_output_is_capped(repo: Path) -> None:
    for i in range(300):
        (repo / f"f{i}.txt").write_text("needle " + "x" * 200 + "\n")
    out = search(repo, "needle")
    assert len(out) < builtin_local._MAX_TOOL_OUTPUT + 200
    assert out.endswith("[output truncated]")


def test_run_bounded_kills_a_process_that_outlives_the_tool_limit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builtin_local, "_TOOL_TIMEOUT_S", 0.2)
    started = time.monotonic()
    with pytest.raises(ToolError, match="timed out"):
        builtin_local._run_bounded(
            [sys.executable, "-c", "import time; time.sleep(30)"], repo, None, 1000
        )
    assert time.monotonic() - started < 5


def test_run_bounded_stops_a_chatty_process_at_the_output_cap(repo: Path) -> None:
    script = "while True: print('x' * 1000)"
    started = time.monotonic()
    code, out, _, truncated = builtin_local._run_bounded(
        [sys.executable, "-c", script], repo, None, 5000
    )
    assert truncated
    assert len(out) <= 5000
    assert code != 0
    assert time.monotonic() - started < 5


def _finish_before_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every spawned process exit before `_run_bounded` first polls it (no timing)."""
    real_popen = subprocess.Popen

    def popen_then_wait(*args: Any, **kwargs: Any) -> "subprocess.Popen[bytes]":
        proc = real_popen(*args, **kwargs)
        proc.wait()
        return proc

    monkeypatch.setattr(builtin_local.subprocess, "Popen", popen_then_wait)


def _emit(size: int) -> list[str]:
    return [sys.executable, "-c", f"import sys; sys.stdout.write('x' * {size})"]


def test_run_bounded_reports_truncation_when_the_process_exits_before_polling(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _finish_before_polling(monkeypatch)
    code, out, _, truncated = builtin_local._run_bounded(_emit(20_000), repo, None, 5000)
    assert code == 0  # it exited on its own; the polling loop never saw it
    assert len(out) == 5000
    assert truncated is True


def test_run_bounded_does_not_report_truncation_at_exactly_the_cap(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _finish_before_polling(monkeypatch)
    _, out, _, truncated = builtin_local._run_bounded(_emit(5000), repo, None, 5000)
    assert len(out) == 5000
    assert truncated is False


def test_run_bounded_reports_truncation_one_byte_over_the_cap(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _finish_before_polling(monkeypatch)
    _, out, _, truncated = builtin_local._run_bounded(_emit(5001), repo, None, 5000)
    assert len(out) == 5000
    assert truncated is True


def test_run_bounded_reports_the_task_deadline_not_the_tool_limit(repo: Path) -> None:
    started = time.monotonic()
    with pytest.raises(ToolDeadlineError, match="task deadline"):
        builtin_local._run_bounded(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            repo,
            time.monotonic() + 0.2,
            1000,
        )
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_run_bounded_cleans_up_group_when_polling_is_interrupted(
    repo: Path, monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    class Interrupted:
        def poll(self) -> None:
            raise error()

    process = Interrupted()
    cleaned: list[object] = []
    monkeypatch.setattr(builtin_local.subprocess, "Popen", lambda *_a, **_kw: process)
    monkeypatch.setattr(builtin_local, "_kill", cleaned.append)
    with pytest.raises(error):
        builtin_local._run_bounded(["unused"], repo, None, 1000)
    assert cleaned == [process]


PAST_DEADLINE_CALLS: dict[str, Callable[[Path, float], str]] = {
    "read_file": lambda root, past: read_file(root, "a.py", deadline=past),
    "search": lambda root, past: search(root, "x", deadline=past),
    "apply_patch": lambda root, past: apply_patch(root, PATCH, deadline=past),
}


@pytest.mark.parametrize("tool", sorted(PAST_DEADLINE_CALLS))
def test_tools_refuse_to_start_after_the_deadline(repo: Path, tool: str) -> None:
    call = PAST_DEADLINE_CALLS[tool]
    with pytest.raises(ToolDeadlineError):
        call(repo, time.monotonic() - 1)
    assert (repo / "a.py").read_text() == "x = 1\n"


def test_apply_patch_refuses_an_oversized_patch(repo: Path) -> None:
    huge = PATCH + "+" + "y" * (builtin_local._MAX_PATCH_BYTES + 1) + "\n"
    with pytest.raises(ToolError, match="larger than"):
        apply_patch(repo, huge)


# -- task deadline through the model and tools --------------------------------------------------


class StubClient:
    """Stands in for LocalClient: scripted replies (text or an exception), calls recorded."""

    model = "stub"

    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> ChatResult:
        self.calls.append({"messages": [dict(m) for m in messages], **kwargs})
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(text=item, usage=None, duration_s=0.0)


def stub_adapter(repo: Path, client: StubClient) -> BuiltinLocalAdapter:
    return BuiltinLocalAdapter(cast(LocalClient, client), lambda: True, runs_dir=repo.parent / "r")


def test_every_model_turn_gets_the_same_absolute_task_deadline(repo: Path) -> None:
    client = StubClient(
        [action_text("read_file", path="a.py"), action_text("finish", summary="ok")]
    )
    before = time.monotonic()
    stub_adapter(repo, client).run(TaskSpec(id="d", text="x", timeout_s=60), repo, True, None)
    deadlines = {call["deadline"] for call in client.calls}
    assert len(deadlines) == 1
    assert before + 60 <= deadlines.pop() <= time.monotonic() + 60


def test_a_client_deadline_error_ends_the_run_as_a_timeout(repo: Path) -> None:
    client = StubClient([DeadlineExceededError("budget gone")])
    result = stub_adapter(repo, client).run(TASK, repo, False, None)
    assert result.error_kind == "timeout"
    assert result.ok is False


def test_search_truncation_notice_reaches_the_next_model_turn(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builtin_local.shutil, "which", lambda _n: "/bin/rg")
    monkeypatch.setattr(builtin_local, "_run_bounded", lambda *_a: (0, "x" * 8000, "", True))
    client = StubClient([action_text("search", pattern="x"), action_text("finish")])
    stub_adapter(repo, client).run(TASK, repo, True, None)
    output = client.calls[1]["messages"][-1]["content"]
    assert output.endswith("[output truncated]")
    assert len(output.removeprefix("Result of search:\n")) <= builtin_local._MAX_TOOL_OUTPUT


def test_read_continuation_notice_reaches_the_next_model_turn(repo: Path) -> None:
    (repo / "long.txt").write_text("one line " * 80 + "\n" + ("x" * 500 + "\n") * 50)
    client = StubClient([action_text("read_file", path="long.txt"), action_text("finish")])
    stub_adapter(repo, client).run(TASK, repo, True, None)
    output = client.calls[1]["messages"][-1]["content"]
    assert "[truncated: call read_file again with start=" in output
    assert output.endswith("]")


def test_read_continuation_preserves_every_whole_line(repo: Path) -> None:
    (repo / "page.txt").write_text(("x" * 1995 + "\n") * 5)
    first = read_file(repo, "page.txt")
    assert first.endswith("[truncated: call read_file again with start=4]")
    second = read_file(repo, "page.txt", start=4)
    displayed = [
        line
        for page in (first, second)
        for line in page.splitlines()
        if line.partition(": ")[0].isdecimal()
    ]
    assert displayed == [f"{number}: " + "x" * 1995 for number in range(1, 6)]


def test_a_task_deadline_hit_inside_a_tool_ends_the_run_as_a_timeout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def out_of_time(*_a: Any, **_k: Any) -> str:
        raise ToolDeadlineError("task deadline reached during rg")

    monkeypatch.setattr(builtin_local, "search", out_of_time)
    client = StubClient([action_text("search", pattern="x"), action_text("finish")])
    result = stub_adapter(repo, client).run(TASK, repo, True, None)
    assert result.error_kind == "timeout"
    assert len(client.calls) == 1


def test_a_silent_model_cannot_outlast_the_task_timeout(repo: Path) -> None:
    from fake_openai_server import FakeOpenAIServer

    with FakeOpenAIServer() as server:
        server.first_byte_delay_s = 10.0
        client = LocalClient(server.endpoint, server.model, lambda e: {}, timeout_s=300)
        adapter = BuiltinLocalAdapter(client, lambda: True, runs_dir=repo.parent / "r")
        started = time.monotonic()
        result = adapter.run(TaskSpec(id="s", text="x", timeout_s=0.5), repo, False, None)
    assert result.error_kind == "timeout"
    assert time.monotonic() - started < 4


# -- tool failures are normalized ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raised", "shown"),
    [
        (PermissionError("nope"), "error: read_file failed (PermissionError)"),
        (
            UnicodeDecodeError("utf-8", b"", 0, 1, "bad"),
            "error: read_file failed (UnicodeDecodeError)",
        ),
        (subprocess.SubprocessError("boom"), "error: read_file failed (SubprocessError)"),
    ],
)
def test_unexpected_tool_exceptions_become_model_visible_errors(
    repo: Path, monkeypatch: pytest.MonkeyPatch, raised: Exception, shown: str
) -> None:
    def explode(*_a: Any, **_k: Any) -> str:
        raise raised

    monkeypatch.setattr(builtin_local, "read_file", explode)
    client = StubClient([action_text("read_file", path="a.py"), action_text("finish", summary="s")])
    result = stub_adapter(repo, client).run(TASK, repo, True, None)
    assert shown in client.calls[1]["messages"][-1]["content"]
    assert result.ok is True


def test_a_missing_binary_is_reported_not_raised(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builtin_local.shutil, "which", lambda _n: "/bin/rg")
    monkeypatch.setattr(
        builtin_local, "_run_bounded", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError())
    )
    adapter_out = BuiltinLocalAdapter._dispatch(
        repo, builtin_local._Action.model_validate_json(action_text("search", pattern="x")), True
    )
    assert adapter_out == "error: search failed (FileNotFoundError)"
