"""Native convention exceptions inspect historical targets as well as current bytes."""

from pathlib import Path

from test_m3_orchestration_support import init_repo

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.routing_history import check_baseline
from agentstack.workspace.git import git


def test_old_private_agents_target_is_not_hidden_by_current_public_conventions(
    tmp_path: Path,
) -> None:
    repo = init_repo(tmp_path)
    (repo / "AGENTS.md").write_text("api_key = sk-" + "a" * 24)
    (repo / "CLAUDE.md").symlink_to("AGENTS.md")
    git(repo, "add", "AGENTS.md", "CLAUDE.md")
    git(
        repo,
        "-c",
        "user.name=T",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "private baseline",
    )
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "AGENTS.md").write_text("Public project instructions.")
    result = check_baseline(
        RoutingContext(repo_root=repo, base_commit=base, paths=["CLAUDE.md"]), Privacy()
    )
    assert result


def test_public_native_baseline_link_has_a_regular_fully_inspected_target(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    (repo / "AGENTS.md").write_text("Public project instructions.")
    (repo / "CLAUDE.md").symlink_to("AGENTS.md")
    git(repo, "add", "AGENTS.md", "CLAUDE.md")
    git(
        repo,
        "-c",
        "user.name=T",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "public baseline",
    )
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert (
        check_baseline(
            RoutingContext(repo_root=repo, base_commit=base, paths=["CLAUDE.md"]), Privacy()
        )
        == []
    )
