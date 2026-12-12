"""The ripgrep runner: literal-only arguments, no config, and hard time/output/process bounds."""

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from test_m4_select_support import make_snapshot, select

from agentstack.context import select_search
from agentstack.context.select_search import SearchResult, search


def tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "r"
    root.mkdir()
    for name, body in files.items():
        (root / name).write_text(body, encoding="utf-8")
    return root


def fake_rg(tmp_path: Path, body: str) -> str:
    """An executable standing in for ripgrep."""
    script = tmp_path / "fake-rg"
    script.write_text(f"#!{sys.executable}\nimport os, sys, time, subprocess\n{body}\n")
    script.chmod(0o755)
    return str(script)


def run(root: Path, names: list[str], terms: list[str], rg: str = "rg", **kw: Any) -> SearchResult:
    return search(root, names, terms, rg_binary=rg, deadline=kw.get("deadline"))


def gone(pid: int) -> bool:
    for _ in range(200):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return True
        time.sleep(0.01)
    return False


def test_real_ripgrep_reports_lines_and_terms_case_insensitively(tmp_path: Path) -> None:
    root = tree(tmp_path, {"a.py": "x\nAlpha beta\nALPHA\n"})
    result = run(root, ["a.py"], ["alpha", "beta"])
    assert result.searched
    assert result.hits == {"a.py": {2: {"alpha", "beta"}, 3: {"alpha"}}}


def test_no_match_is_a_successful_search(tmp_path: Path) -> None:
    result = run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["zebra"])
    assert (result.searched, result.hits, result.warning) == (True, {}, "")


def test_dash_and_regex_terms_are_searched_literally(tmp_path: Path) -> None:
    root = tree(tmp_path, {"a.txt": "--pre=boom\n.*\n$(touch pwned)\nplain\n"})
    terms = ["--pre=boom", ".*", "$(touch pwned)"]
    result = run(root, ["a.txt"], terms)
    assert sorted(result.hits["a.txt"]) == [1, 2, 3]
    assert not (root / "pwned").exists()


def test_a_file_named_like_an_option_is_just_a_file(tmp_path: Path) -> None:
    root = tree(tmp_path, {"--pre=sh": "needle\n", "-L": "needle\n"})
    assert sorted(run(root, ["--pre=sh", "-L"], ["needle"]).hits) == ["--pre=sh", "-L"]


def test_a_ripgrep_config_file_cannot_add_a_preprocessor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "preprocessor-ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f'#!/bin/sh\ntouch {marker}\ncat "$1"\n')
    hook.chmod(0o755)
    config = tmp_path / "rgrc"
    config.write_text(f"--pre={hook}\n")
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(config))
    root = tree(tmp_path, {"a.py": "needle\n"})
    assert run(root, ["a.py"], ["needle"]).hits
    assert not marker.exists()


def test_the_argument_list_disables_config_following_and_preprocessing(tmp_path: Path) -> None:
    log = tmp_path / "argv"
    rg = fake_rg(
        tmp_path,
        f"open({str(log)!r}, 'w').write(repr((sys.argv[1:], "
        "os.environ.get('RIPGREP_CONFIG_PATH'))))\nsys.exit(1)",
    )
    os.environ["RIPGREP_CONFIG_PATH"] = "/nonexistent"
    try:
        run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["-danger"], rg)
    finally:
        del os.environ["RIPGREP_CONFIG_PATH"]
    argv, config = eval(log.read_text())  # noqa: S307 - written by this test
    assert config is None
    for flag in ("--no-config", "--no-follow", "--no-pre", "--no-search-zip", "--fixed-strings"):
        assert flag in argv
    assert argv[argv.index("-danger") - 1] == "-e"
    assert argv[-2:] == ["--", "a.py"]
    assert not {"--follow", "-L", "-z", "--search-zip", "--pre"} & set(argv)


def test_very_long_lines_never_reach_the_output(tmp_path: Path) -> None:
    root = tree(tmp_path, {"a.min.js": "x" * 900_000 + "needle" + "y" * 900_000 + "\n"})
    result = run(root, ["a.min.js"], ["needle"])
    assert result.hits == {"a.min.js": {1: {"needle"}}}
    assert not result.truncated


def test_matches_per_file_are_capped(tmp_path: Path) -> None:
    root = tree(tmp_path, {"a.py": "needle\n" * 500})
    assert len(run(root, ["a.py"], ["needle"]).hits["a.py"]) == 50


def test_many_files_are_searched_in_batches(tmp_path: Path) -> None:
    names = [f"f{i:03}.py" for i in range(450)]
    root = tree(tmp_path, dict.fromkeys(names, "needle\n"))
    assert len(run(root, names, ["needle"]).hits) == 450


def flood(tmp_path: Path, forever: bool) -> str:
    loop = "while True" if forever else "for _ in range(2000)"
    return fake_rg(tmp_path, f"{loop}:\n    sys.stdout.buffer.write(b'a.py\\x001:needle\\n' * 100)")


def test_endless_output_is_cut_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(select_search, "MAX_OUTPUT_BYTES", 10_000)
    started = time.monotonic()
    result = run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["needle"], flood(tmp_path, True))
    assert result.truncated
    assert "output limit" in result.warning
    assert time.monotonic() - started < 5


def test_truncation_is_reported_even_if_the_process_exits_before_polling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = subprocess.Popen

    def finished(*args: Any, **kwargs: Any) -> "subprocess.Popen[bytes]":
        proc = real(*args, **kwargs)
        proc.wait()
        return proc

    monkeypatch.setattr(select_search.subprocess, "Popen", finished)
    monkeypatch.setattr(select_search, "MAX_OUTPUT_BYTES", 10_000)
    result = run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["needle"], flood(tmp_path, False))
    assert result.truncated


def sleeper(tmp_path: Path) -> tuple[str, Path]:
    """A fake rg that starts a child process and hangs."""
    pids = tmp_path / "pids"
    body = (
        "child = subprocess.Popen(['sleep', '30'])\n"
        f"open({str(pids)!r} + '.tmp', 'w').write(str(child.pid))\n"
        f"os.rename({str(pids)!r} + '.tmp', {str(pids)!r})\n"
        "time.sleep(30)"
    )
    return fake_rg(tmp_path, body), pids


def test_a_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    rg, pids = sleeper(tmp_path)
    root = tree(tmp_path, {"a.py": "x\n"})
    result = run(root, ["a.py"], ["needle"], rg, deadline=time.monotonic() + 1.5)
    assert not result.searched
    assert "timed out" in result.warning
    assert gone(int(pids.read_text()))


def test_an_interrupt_kills_the_whole_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rg, pids = sleeper(tmp_path)
    real_sleep = time.sleep

    def interrupt_once_running(seconds: float) -> None:
        if pids.exists():
            raise KeyboardInterrupt
        real_sleep(seconds)

    root = tree(tmp_path, {"a.py": "x\n"})
    monkeypatch.setattr(select_search.time, "sleep", interrupt_once_running)
    with pytest.raises(KeyboardInterrupt):
        run(root, ["a.py"], ["needle"], rg)
    monkeypatch.undo()
    assert gone(int(pids.read_text()))


def test_a_failing_ripgrep_is_not_trusted(tmp_path: Path) -> None:
    rg = fake_rg(tmp_path, "sys.stdout.buffer.write(b'a.py\\x001:needle\\n')\nsys.exit(2)")
    result = run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["needle"], rg)
    assert (result.searched, result.hits) == (False, {})
    assert "failed" in result.warning


def test_a_poll_interrupt_cannot_interrupt_group_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rg, pids = sleeper(tmp_path)
    real = subprocess.Popen

    def polling_process(*args: Any, **kwargs: Any) -> "subprocess.Popen[bytes]":
        proc = real(*args, **kwargs)
        original = proc.poll

        def interrupted_poll() -> int | None:
            if pids.exists():
                raise KeyboardInterrupt
            return original()

        monkeypatch.setattr(proc, "poll", interrupted_poll)
        return proc

    monkeypatch.setattr(select_search.subprocess, "Popen", polling_process)
    root = tree(tmp_path, {"a.py": "x\n"})
    with pytest.raises(KeyboardInterrupt):
        run(root, ["a.py"], ["needle"], rg)
    assert gone(int(pids.read_text()))


def test_finished_leader_does_not_leave_a_background_child(tmp_path: Path) -> None:
    pids = tmp_path / "pids"
    rg = fake_rg(
        tmp_path,
        "child = subprocess.Popen(['sleep', '30'])\n"
        f"open({str(pids)!r}, 'w').write(str(child.pid))\n"
        "sys.exit(1)",
    )
    root = tree(tmp_path, {"a.py": "x\n"})
    assert run(root, ["a.py"], ["needle"], rg).searched
    assert gone(int(pids.read_text()))


def test_unrequested_paths_terms_and_partial_records_are_ignored(tmp_path: Path) -> None:
    output = (
        b"a.py\x001:needle\n/etc/passwd\x001:needle\na.py\x00x:needle\n"
        b"a.py\x002:SOURCE LINE\na.py\x003:need"
    )
    rg = fake_rg(tmp_path, f"sys.stdout.buffer.write({output!r})")
    result = run(tree(tmp_path, {"a.py": "x\n"}), ["a.py"], ["needle"], rg)
    assert result.hits == {"a.py": {1: {"needle"}}}


def test_the_selector_marks_a_truncated_search_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(select_search, "MAX_OUTPUT_BYTES", 10_000)
    snapshot = make_snapshot(tmp_path / "r", {"a.py": "needle\n"})
    pack = select(snapshot, "needle", rg=flood(tmp_path, True))
    assert pack.complete is False
    assert any("output limit" in w for w in pack.warnings)
