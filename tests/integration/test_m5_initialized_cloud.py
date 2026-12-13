"""Initialization's owned native convention links must not widen or break cloud admission."""

from collections.abc import Callable
from pathlib import Path

import pytest
from test_m3_director_support import git, init_repo

from agentstack.adapters.fake import FakeAdapter
from agentstack.config import Config
from agentstack.contracts import SurfaceRequest, TaskRecord
from agentstack.director import runtime
from agentstack.onboarding.init import ProjectInitializer
from agentstack.surfaces.service import RuntimeSurfaceService


def initialized(root: Path) -> Path:
    """Initialize and explicitly commit setup in a temporary public fixture repository."""
    repo = init_repo(root)
    initializer = ProjectInitializer()
    initializer.apply(initializer.plan(repo, verify="true"))
    return repo


def delegate(repo: Path, tmp: Path) -> tuple[bool, int]:
    """Use a fake account-backed adapter through real runtime admission; no network."""
    git(
        repo,
        "add",
        "AGENTS.md",
        "CLAUDE.md",
        "GEMINI.md",
        "agentstack.yaml",
        ".mcp.json",
        ".gitignore",
    )
    git(repo, "commit", "-qm", "setup")
    fake = FakeAdapter(name="codex", tier=2, runs_dir=tmp / "runs")

    def factory(
        root: Path,
        config: Config,
        approve: runtime.Approval,
        progress: Callable[[TaskRecord], None],
    ) -> runtime.Runtime:
        return runtime.build_runtime(
            root,
            config,
            approve,
            progress=progress,
            adapters={("codex", 2): fake},
            db_path=tmp / "db",
        )

    response = RuntimeSurfaceService(repo, runtime_factory=factory).call(
        SurfaceRequest(action="delegate", task="review README.md", agent="codex", readonly=True),
        approve=lambda request: True,
        progress=lambda event: None,
    )
    return response.ok, len(fake.calls)


def test_exact_public_convention_links_keep_guarded_cloud_route_available(tmp_path: Path) -> None:
    repo = initialized(tmp_path / "repo")
    assert delegate(repo, tmp_path) == (True, 1)


@pytest.mark.parametrize("target", ["README.md", "../outside.md", "secrets/key.env"])
def test_other_convention_links_remain_fail_closed(tmp_path: Path, target: str) -> None:
    repo = initialized(tmp_path / "repo")
    (repo / "CLAUDE.md").unlink()
    (repo / "CLAUDE.md").symlink_to(target)
    assert delegate(repo, tmp_path) == (False, 0)


def test_native_conventions_with_private_references_stay_local(tmp_path: Path) -> None:
    repo = initialized(tmp_path / "repo")
    with (repo / "AGENTS.md").open("a") as stream:
        stream.write("\nConsult secrets/key.env before working.\n")
    secret = repo / "secrets/key.env"
    secret.parent.mkdir()
    secret.write_text("private source")
    git(repo, "add", "secrets/key.env")
    assert delegate(repo, tmp_path) == (False, 0)
