"""Privacy lock (§5.5 rule 1): paths, symlinks, traversal, secrets and redaction."""

from pathlib import Path

import pytest

from agentstack.config import Privacy
from agentstack.contracts import RoutingContext
from agentstack.director.privacy import check_privacy
from agentstack.director.routing_globs import matching_glob
from agentstack.director.routing_refs import extract_references

POLICY = Privacy()
AWS_KEY = "AKIA" + "Q" * 16  # built at runtime so the source holds no literal key
PEM_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hi')\n")
    (root / "secrets").mkdir()
    (root / "secrets" / "token.txt").write_text("private\n")
    return root


def _ctx(repo: Path, **kw: object) -> RoutingContext:
    return RoutingContext.model_validate({"repo_root": repo, **kw})


def test_clean_task_is_not_locked(repo: Path) -> None:
    verdict = check_privacy("Add logging to src/app.py", _ctx(repo), POLICY)
    assert not verdict.local_only


def test_local_only_context_path_locks(repo: Path) -> None:
    verdict = check_privacy("Tidy this", _ctx(repo, paths=["secrets/token.txt"]), POLICY)
    assert verdict.local_only


def test_task_text_env_reference_locks(repo: Path) -> None:
    verdict = check_privacy("Set PORT in .env to 9000", _ctx(repo), POLICY)
    assert verdict.local_only


def test_secret_in_task_text_locks(repo: Path) -> None:
    verdict = check_privacy(f"Use key {AWS_KEY} for uploads", _ctx(repo), POLICY)
    assert verdict.local_only


def test_reasons_never_echo_the_secret(repo: Path) -> None:
    verdict = check_privacy(f"Use key {AWS_KEY} for uploads", _ctx(repo), POLICY)
    assert all(AWS_KEY not in reason for reason in verdict.reasons)


def test_secret_in_git_status_summary_locks(repo: Path) -> None:
    verdict = check_privacy("Fix the build", _ctx(repo, status_summary=AWS_KEY), POLICY)
    assert verdict.local_only


def test_private_key_in_referenced_file_locks(repo: Path) -> None:
    (repo / "deploy.pem").write_text(PEM_HEADER + "\nabc\n")
    verdict = check_privacy("Check deploy.pem formatting", _ctx(repo), POLICY)
    assert verdict.local_only


def test_parent_traversal_locks(repo: Path) -> None:
    verdict = check_privacy("Read ../outside.txt", _ctx(repo), POLICY)
    assert verdict.local_only


def test_traversal_back_into_local_only_dir_locks(repo: Path) -> None:
    verdict = check_privacy("Edit src/../secrets/token.txt", _ctx(repo), POLICY)
    assert verdict.local_only


def test_symlink_into_local_only_dir_locks(repo: Path) -> None:
    (repo / "notes.txt").symlink_to(repo / "secrets" / "token.txt")
    verdict = check_privacy("Summarize notes.txt", _ctx(repo), POLICY)
    assert verdict.local_only


def test_symlink_outside_repo_locks(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere.txt").write_text("x\n")
    (repo / "link.txt").symlink_to(tmp_path / "elsewhere.txt")
    verdict = check_privacy("Summarize link.txt", _ctx(repo), POLICY)
    assert verdict.local_only


def test_symlink_loop_locks(repo: Path) -> None:
    (repo / "a.txt").symlink_to(repo / "b.txt")
    (repo / "b.txt").symlink_to(repo / "a.txt")
    verdict = check_privacy("Open a.txt", _ctx(repo), POLICY)
    assert verdict.local_only


def test_home_reference_locks(repo: Path) -> None:
    verdict = check_privacy("Copy ~/.ssh/id_rsa here", _ctx(repo), POLICY)
    assert verdict.local_only


def test_env_var_reference_locks(repo: Path) -> None:
    verdict = check_privacy("Load $HOME/config.yaml", _ctx(repo), POLICY)
    assert verdict.local_only


def test_directory_containing_local_only_file_locks(repo: Path) -> None:
    (repo / "config").mkdir()
    (repo / "config" / "prod.env").write_text("X=1\n")
    verdict = check_privacy("Refactor config/", _ctx(repo), POLICY)
    assert verdict.local_only


def test_wildcard_reference_to_local_only_locks(repo: Path) -> None:
    verdict = check_privacy("Normalize every *.env file", _ctx(repo), POLICY)
    assert verdict.local_only


def test_secret_scan_disabled_ignores_content(repo: Path) -> None:
    policy = Privacy(local_only=[], secret_scan=False)
    verdict = check_privacy(f"Use key {AWS_KEY}", _ctx(repo), policy)
    assert not verdict.local_only


def test_absolute_path_via_symlinked_root_stays_inside(repo: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(repo)
    ctx = _ctx(alias, paths=[str(alias / "src" / "app.py")])
    assert not check_privacy("Tidy", ctx, POLICY).local_only


def test_urls_are_not_file_references() -> None:
    assert extract_references("See https://example.com/a/../../b and mail me@x.org") == []


def test_bare_glob_matches_at_any_depth() -> None:
    assert matching_glob("a/b/prod.env", ["*.env"]) == "*.env"


def test_directory_glob_covers_nested_files() -> None:
    assert matching_glob("secrets/a/b.txt", ["secrets/**"]) == "secrets/**"


def test_glob_named_directory_covers_its_contents() -> None:
    assert matching_glob("vault/key.txt", ["vault"]) == "vault"


def test_glob_match_is_case_insensitive() -> None:
    assert matching_glob("Secrets/token.txt", ["secrets/**"]) == "secrets/**"
