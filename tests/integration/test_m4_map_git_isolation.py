"""Mapping a hostile temporary repository runs no configured Git program and alters no source."""

import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

from agentstack.context.map_errors import RepositoryMapError
from agentstack.context.repomap import RepositoryMapBuilder
from agentstack.contracts import TokenEstimate


class WordCounter:
    """Whitespace word count as an explicit estimate."""

    def count(self, text: str) -> TokenEstimate:
        return TokenEstimate(value=len(text.split()), method="estimate", identity="words/1")


@pytest.fixture(autouse=True)
def _isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed test argv
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _script(path: Path, marker: Path) -> Path:
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def hostile(tmp_path: Path) -> tuple[Path, Path]:
    """A committed repo whose local config names marker-writing filters, hooks and fsmonitor."""
    repo, markers = tmp_path / "repo", tmp_path / "markers"
    repo.mkdir()
    markers.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("def run():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    hooks = repo / "evil-hooks"
    hooks.mkdir()
    for hook in ("post-index-change", "pre-commit", "post-checkout", "reference-transaction"):
        _script(hooks / hook, markers / hook)
    filter_cmd = _script(tmp_path / "filter.sh", markers / "filter")
    fsmonitor = _script(tmp_path / "fsmonitor.sh", markers / "fsmonitor")
    (repo / ".gitattributes").write_text("* filter=evil diff=evil\n")
    for key, value in (
        ("core.hooksPath", str(hooks)),
        ("core.fsmonitor", str(fsmonitor)),
        ("filter.evil.clean", str(filter_cmd)),
        ("filter.evil.smudge", str(filter_cmd)),
        ("filter.evil.process", str(filter_cmd)),
        ("filter.evil.required", "true"),
        ("diff.evil.textconv", str(filter_cmd)),
        ("diff.external", str(filter_cmd)),
    ):
        _git(repo, "config", key, value)
    return repo, markers


def _build(repo: Path, *, persist: bool) -> None:
    deadline = time.monotonic() + 30
    RepositoryMapBuilder(None, WordCounter()).build(repo, deadline=deadline, persist=persist)


def _source_state(repo: Path) -> dict[str, bytes]:
    state: dict[str, bytes] = {}
    for current, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d != ".agentstack"]
        for name in names:
            path = Path(current) / name
            if not path.is_symlink():
                state[str(path.relative_to(repo))] = path.read_bytes()
    return state


def test_build_runs_no_configured_git_program(hostile: tuple[Path, Path]) -> None:
    repo, markers = hostile
    _build(repo, persist=True)
    assert sorted(p.name for p in markers.iterdir()) == []


def test_build_leaves_source_and_git_metadata_unchanged(hostile: tuple[Path, Path]) -> None:
    repo, _ = hostile
    before = _source_state(repo)
    _build(repo, persist=True)
    assert _source_state(repo) == before


def test_validate_runs_no_configured_git_program(hostile: tuple[Path, Path]) -> None:
    repo, markers = hostile
    builder = RepositoryMapBuilder(None, WordCounter())
    snapshot = builder.build(repo, deadline=time.monotonic() + 30, persist=False)
    builder.validate(snapshot, deadline=time.monotonic() + 30)
    assert list(markers.iterdir()) == []


def test_configured_merge_driver_is_refused_by_safe_runner(hostile: tuple[Path, Path]) -> None:
    repo, _ = hostile
    _git(repo, "config", "merge.evil.driver", str(repo / "never-run.sh"))
    with pytest.raises(RepositoryMapError):
        _build(repo, persist=False)
