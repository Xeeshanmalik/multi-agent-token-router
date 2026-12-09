"""Built-in local worker: path confinement, patching and the tool loop (MockTransport only)."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentstack.adapters.builtin_local import (
    BuiltinLocalAdapter,
    ToolError,
    apply_patch,
    read_file,
    resolve_inside,
    search,
)
from agentstack.contracts import Adapter, TaskSpec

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


def _reply(message: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        },
    )


def _call(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": call_id, "function": {"name": name, "arguments": json.dumps(args)}}],
    }


def make_adapter(repo: Path, replies: list[httpx.Response], seen: list[Any]) -> BuiltinLocalAdapter:
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return queue.pop(0)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return BuiltinLocalAdapter(model="m", client=client, runs_dir=repo.parent / "runs")


def test_satisfies_adapter_protocol(repo: Path) -> None:
    assert isinstance(make_adapter(repo, [], []), Adapter)


def test_tool_loop_patches_and_finishes(repo: Path) -> None:
    finish = {"status": "done", "summary": "set x to 2", "files_changed": [], "followups": []}
    seen: list[Any] = []
    adapter = make_adapter(
        repo,
        [
            _reply(_call("1", "read_file", {"path": "a.py"})),
            _reply(_call("2", "apply_patch", {"patch": PATCH})),
            _reply(_call("3", "finish", finish)),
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


def test_out_of_dir_tool_call_returns_error_to_model(repo: Path) -> None:
    finish = {"status": "failed", "summary": "blocked", "files_changed": [], "followups": []}
    seen: list[Any] = []
    adapter = make_adapter(
        repo,
        [
            _reply(_call("1", "read_file", {"path": "../outside.txt"})),
            _reply(_call("2", "finish", finish)),
        ],
        seen,
    )
    result = adapter.run(TASK, repo, readonly=False, resume=None)
    tool_msg = seen[1]["messages"][-1]
    assert tool_msg["role"] == "tool"
    assert "outside the task directory" in tool_msg["content"]
    assert "secret" not in tool_msg["content"]
    assert not result.ok


def test_readonly_hides_apply_patch_and_refuses_it(repo: Path) -> None:
    finish = {"status": "done", "summary": "ok", "files_changed": [], "followups": []}
    seen: list[Any] = []
    adapter = make_adapter(
        repo,
        [_reply(_call("1", "apply_patch", {"patch": PATCH})), _reply(_call("2", "finish", finish))],
        seen,
    )
    adapter.run(TASK, repo, readonly=True, resume=None)
    names = [t["function"]["name"] for t in seen[0]["tools"]]
    assert "apply_patch" not in names
    assert (repo / "a.py").read_text() == "x = 1\n"


def test_plain_json_answer_without_finish_is_accepted(repo: Path) -> None:
    text = '```json\n{"status":"done","summary":"s","files_changed":[],"followups":[]}\n```'
    adapter = make_adapter(repo, [_reply({"role": "assistant", "content": text})], [])
    assert adapter.run(TASK, repo, readonly=True, resume=None).ok


def test_rate_limit_and_server_down_are_classified(repo: Path) -> None:
    limited = make_adapter(repo, [httpx.Response(429, text="rate limit")], [])
    assert limited.run(TASK, repo, False, None).error_kind == "rate_limit"

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    down = BuiltinLocalAdapter(
        model="m",
        client=httpx.Client(transport=httpx.MockTransport(boom)),
        runs_dir=repo.parent / "runs",
    )
    assert down.run(TASK, repo, False, None).error_kind == "crash"


def test_turn_cap_stops_the_loop(repo: Path) -> None:
    replies = [_reply(_call(str(i), "read_file", {"path": "a.py"})) for i in range(3)]
    adapter = make_adapter(repo, replies, [])
    adapter._max_turns = 3
    result = adapter.run(TASK, repo, readonly=True, resume=None)
    assert result.error_kind == "crash"
    assert "turns" in result.summary
