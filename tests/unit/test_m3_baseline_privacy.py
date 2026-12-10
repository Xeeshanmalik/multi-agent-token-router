"""Privacy checks inspect original Git blobs without sending them to a model."""

import subprocess
from pathlib import Path

import pytest

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.privacy import check_privacy


def baseline(repo: Path, content: str) -> str:
    """Create an isolated baseline and return its SHA before replacing the file safely."""

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed local Git commands in a temporary repo
            ["git", "-C", str(repo), *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@localhost")
    git("config", "commit.gpgsign", "false")
    (repo / "old.txt").write_text(content)
    git("add", "old.txt")
    git("commit", "-q", "-m", "baseline")
    sha = git("rev-parse", "HEAD")
    (repo / "old.txt").write_text("safe replacement\n")
    return sha


@pytest.mark.parametrize(
    ("content", "scan", "locked"),
    [
        ("api_key = 'synthetic-review-secret'\n", True, True),
        ("safe original\n", True, False),
        ("x" * ((1 << 20) + 1), True, True),
        ("api_key = 'synthetic-review-secret'\n", False, False),
        ("safe original\r\n", True, False),
    ],
)
def test_bounded_baseline_inspection_respects_policy(
    tmp_path: Path,
    content: str,
    scan: bool,
    locked: bool,
) -> None:
    sha = baseline(tmp_path, content)
    context = RoutingContext(repo_root=tmp_path, paths=["old.txt"], base_commit=sha)
    result = check_privacy("review old.txt", context, Privacy(secret_scan=scan))
    assert result.local_only is locked


def test_unavailable_baseline_fails_privacy_closed(tmp_path: Path) -> None:
    baseline(tmp_path, "safe original\n")
    context = RoutingContext(repo_root=tmp_path, paths=["old.txt"], base_commit="f" * 40)
    result = check_privacy("review old.txt", context, Privacy())
    assert result.local_only
    assert "task-local history cannot be safely inspected" in result.reasons
