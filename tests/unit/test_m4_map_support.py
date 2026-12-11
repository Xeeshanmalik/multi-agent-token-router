"""Shared typed fakes and temporary-repository helpers for the B1 map tests (no tests here)."""

import os
import subprocess
import time
from pathlib import Path

import pytest

from agentstack.context.repomap import RepositoryMapBuilder
from agentstack.contracts import LocalTextResult, TokenEstimate, TokenUsage

COUNTER_ID = "fake-words/1"


class FakeCounter:
    """Counts whitespace-separated words as an explicit estimate."""

    def count(self, text: str) -> TokenEstimate:
        return TokenEstimate(value=len(text.split()), method="estimate", identity=COUNTER_ID)


class FakeLocal:
    """Records summarize calls; returns a scripted reply or raises a scripted error."""

    def __init__(
        self,
        reply: str = "Handles the module's main logic.",
        *,
        identity: str = "fake-local/1",
        error: Exception | None = None,
        delay_s: float = 0.0,
        usage: TokenUsage | None = None,
    ) -> None:
        self.identity = identity
        self.reply = reply
        self.error = error
        self.delay_s = delay_s
        self.usage = usage or TokenUsage(
            input_tokens=10, output_tokens=4, method="reported", identity="fake-local"
        )
        self.calls: list[dict[str, object]] = []

    def summarize(self, text: str, *, max_tokens: int, deadline: float | None) -> LocalTextResult:
        self.calls.append({"text": text, "max_tokens": max_tokens, "deadline": deadline})
        time.sleep(self.delay_s)
        if self.error is not None:
            raise self.error
        return LocalTextResult(text=self.reply, usage=self.usage)


def run_git(repo: Path, *args: str) -> str:
    """Run git for test setup only, with identity and no user/system configuration."""
    return subprocess.run(  # noqa: S603 - fixed test argv
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def make_repo(root: Path, files: dict[str, str | bytes]) -> Path:
    """Create a committed repository at `root` holding `files`."""
    root.mkdir(parents=True, exist_ok=True)
    run_git(root, "init", "-q")
    write(root, files)
    run_git(root, "add", "-A")
    run_git(root, "commit", "-q", "-m", "init")
    return root


def write(root: Path, files: dict[str, str | bytes]) -> None:
    """Write text or bytes files under `root`, creating parent directories."""
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")


def snapshot_tree(root: Path) -> dict[str, tuple[bytes | None, int]]:
    """Every path under `root` (including .git) with its bytes (files) and mtime_ns."""
    state: dict[str, tuple[bytes | None, int]] = {}
    for current, dirs, names in os.walk(root):
        for name in [*dirs, *names]:
            path = Path(current) / name
            info = path.lstat()
            data = path.read_bytes() if path.is_file() and not path.is_symlink() else None
            state[str(path.relative_to(root))] = (data, info.st_mtime_ns)
    return state


def later(seconds: float = 30.0) -> float:
    """An absolute monotonic deadline `seconds` from now."""
    return time.monotonic() + seconds


def builder(local: FakeLocal | None = None, **kw: object) -> RepositoryMapBuilder:
    """A builder with the fake counter and optional fake local service."""
    return RepositoryMapBuilder(local, FakeCounter(), **kw)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def isolated_git_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the user's global/system Git configuration out of every test."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
