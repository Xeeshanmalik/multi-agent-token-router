"""Tests for the shared adapter helpers."""

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agentstack.adapters import _common as common
from agentstack.contracts import TaskSpec


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_run_process_captures_output(tmp_path: Path) -> None:
    out = common.run_process([sys.executable, "-c", "print('hi')"], tmp_path, 10)
    assert (out.returncode, out.stdout.strip(), out.timed_out) == (0, "hi", False)


def test_run_process_missing_binary_returns_127(tmp_path: Path) -> None:
    out = common.run_process(["definitely-not-a-binary-xyz"], tmp_path, 10)
    assert out.returncode == 127


def test_run_process_timeout_kills_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child_alive"
    code = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c',\"import time,pathlib;time.sleep(2);"
        f"pathlib.Path(r'{marker}').write_text('x')\"]);time.sleep(60)"
    )
    start = time.monotonic()
    out = common.run_process([sys.executable, "-c", code], tmp_path, 0.5, grace_s=1.0)
    assert out.timed_out
    assert time.monotonic() - start < 10
    time.sleep(2.5)
    assert not marker.exists()  # the grandchild died with the group


def test_classify_error() -> None:
    assert common.classify_error(0, "429") == "none"
    assert common.classify_error(1, "x", timed_out=True) == "timeout"
    assert common.classify_error(1, "Not logged in") == "auth"
    assert common.classify_error(1, "HTTP 429 too many requests") == "rate_limit"
    assert common.classify_error(1, "tool use denied by sandbox") == "tool_denied"
    assert common.classify_error(2, "segfault") == "crash"


def test_redact_removes_secrets() -> None:
    text = "key sk-abcdefghijklmnopqrstuvwx and api_key=supersecretvalue1"
    cleaned = common.redact(text)
    assert "abcdefghijklmnop" not in cleaned
    assert "supersecretvalue1" not in cleaned
    assert "api_key=[REDACTED]" in cleaned


def test_next_run_dir_numbers_attempts(tmp_path: Path) -> None:
    assert common.next_run_dir(tmp_path, "t1").name == "1"
    assert common.next_run_dir(tmp_path, "t1").name == "2"


def test_next_run_dir_is_absolute_for_child_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert common.next_run_dir(Path("runs"), "t1") == tmp_path / "runs" / "t1" / "1"


@pytest.mark.parametrize("task_id", ["", ".", "..", "../escape", "/absolute", "a/b", "a\\b"])
def test_run_dir_refuses_unsafe_task_ids(tmp_path: Path, task_id: str) -> None:
    with pytest.raises(ValueError, match="single directory"):
        common.next_run_dir(tmp_path, task_id)


def test_run_dir_refuses_task_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "task").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        common.next_run_dir(runs, "task")
    assert list(outside.iterdir()) == []


def test_concurrent_run_dir_allocation_is_unique(tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(lambda _: common.next_run_dir(tmp_path, "t1"), range(20)))
    assert len(set(paths)) == 20


def test_git_changed_files_includes_modified_untracked_and_renames(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("1")
    (tmp_path / "old.py").write_text("2")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "init")
    (tmp_path / "a.py").write_text("changed")
    (tmp_path / "new.py").write_text("n")
    _git(tmp_path, "mv", "old.py", "moved.py")
    assert common.git_changed_files(tmp_path) == ["a.py", "moved.py", "new.py"]


def test_git_changed_files_outside_repo_is_empty(tmp_path: Path) -> None:
    assert common.git_changed_files(tmp_path) == []


def test_git_changed_files_excludes_run_artifacts(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    run = common.next_run_dir(tmp_path / ".agentstack" / "runs", "t1")
    (run / "stdout.txt").write_text("worker output")
    (tmp_path / "new.py").write_text("change")
    assert common.git_changed_files(tmp_path) == ["new.py"]


def test_extract_worker_result_from_fenced_block() -> None:
    text = 'ok\n```json\n{"status":"done","summary":"s","files_changed":[],"followups":[]}\n```'
    result = common.extract_worker_result(text)
    assert result is not None
    assert result.summary == "s"


def test_extract_worker_result_rejects_garbage() -> None:
    assert common.extract_worker_result("no json here") is None


def test_coerce_truncates_long_summary() -> None:
    data = {"status": "done", "summary": "w " * 400, "files_changed": [], "followups": []}
    result = common.coerce_worker_result(data)
    assert result is not None
    assert len(result.summary.split()) == 150


def test_build_prompt_points_at_brief_without_inlining_it(tmp_path: Path) -> None:
    task = TaskSpec(id="t", text="do it", brief_path=tmp_path / "b.md")
    prompt = common.build_prompt(task)
    assert f"Read the brief at {tmp_path / 'b.md'}." in prompt
    assert prompt.endswith("do it")


@pytest.mark.parametrize(("model", "expected"), [("m", 0.0051), ("unknown", None), (None, None)])
def test_estimate_cost(tmp_path: Path, model: str | None, expected: float | None) -> None:
    prices = tmp_path / "prices.yaml"
    prices.write_text(
        "models:\n  m: {input_per_mtok: 1.0, cached_input_per_mtok: 0.1, output_per_mtok: 4.0}\n"
    )
    cost = common.estimate_cost(model, 2000, 1000, cached_in=1000, prices_path=prices)
    if expected is None:
        assert cost is None
    else:
        assert cost == pytest.approx(expected)


def test_estimate_cost_without_token_counts_is_none(tmp_path: Path) -> None:
    assert common.estimate_cost("m", None, 5, prices_path=tmp_path / "none.yaml") is None
