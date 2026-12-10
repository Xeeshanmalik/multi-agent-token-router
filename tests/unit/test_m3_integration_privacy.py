"""Independent-review directory and truncated-file secret-scanning reproductions."""

from pathlib import Path

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.privacy import MAX_FILE_SCAN_BYTES, check_privacy


def test_directory_reference_scans_child_file_contents(tmp_path: Path) -> None:
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "config.py").write_text("api_key = 'synthetic-review-secret'\n")
    result = check_privacy("review src/", RoutingContext(repo_root=tmp_path), Privacy())
    assert result.local_only
    assert any("secret pattern" in reason for reason in result.reasons)


def test_oversize_file_is_uncertain_instead_of_treating_prefix_as_complete(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_text(
        "x" * MAX_FILE_SCAN_BYTES + "\napi_key = 'synthetic-review-secret'\n"
    )
    result = check_privacy("review large.txt", RoutingContext(repo_root=tmp_path), Privacy())
    assert result.local_only
    assert any("too large" in reason for reason in result.reasons)


def test_directory_total_scan_budget_fails_closed(tmp_path: Path) -> None:
    folder = tmp_path / "src"
    folder.mkdir()
    for number in range(5):
        (folder / f"file{number}.txt").write_bytes(b"x" * MAX_FILE_SCAN_BYTES)
    result = check_privacy("review src/", RoutingContext(repo_root=tmp_path), Privacy())
    assert result.local_only
    assert any("too large" in reason for reason in result.reasons)


def test_directory_link_inside_repository_cannot_hide_child_secret(tmp_path: Path) -> None:
    source, config = tmp_path / "src", tmp_path / "config"
    source.mkdir()
    config.mkdir()
    (config / "settings.py").write_text("api_key = 'synthetic-review-secret'\n")
    (source / "linked-config").symlink_to("../config", target_is_directory=True)
    assert check_privacy("review src/", RoutingContext(repo_root=tmp_path), Privacy()).local_only


def test_current_path_metadata_is_scanned_for_secret_patterns(tmp_path: Path) -> None:
    name = "sk-" + "s" * 24 + ".txt"
    (tmp_path / name).write_text("safe content")
    context = RoutingContext(repo_root=tmp_path, paths=[name])
    assert check_privacy("review the changed file", context, Privacy()).local_only
