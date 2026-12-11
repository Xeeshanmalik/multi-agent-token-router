"""RepositoryMapBuilder.build: inventory, bounds, symlinks, roots, deadlines and usage."""

import json
import time
from pathlib import Path

import pytest
from test_m4_map_support import (
    FakeLocal,
    builder,
    isolated_git_config,  # noqa: F401 - autouse fixture
    later,
    make_repo,
    run_git,
    write,
)

from agentstack.context.map_errors import RepositoryMapError
from agentstack.contracts import ContextLimits, RepositoryMapService

SENTINEL = "UNIQUE_BODY_SENTINEL_42"
FILES: dict[str, str | bytes] = {
    "app/store.py": f"class Store:\n    def load(self):\n        return '{SENTINEL}'\n",
    "web/view.ts": "export class View {\n  show() {}\n}\n",
    ".gitignore": "*.log\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo", FILES)


def _paths(repo: Path, **kw: object) -> list[str]:
    return [
        f.path
        for f in builder(FakeLocal(), **kw).build(repo, deadline=later(), persist=False).files
    ]


def _file(repo: Path, path: str, **kw: object):
    snapshot = builder(FakeLocal(), **kw).build(repo, deadline=later(), persist=False)
    return next(f for f in snapshot.files if f.path == path)


def test_builder_satisfies_repository_map_service() -> None:
    assert isinstance(builder(), RepositoryMapService)


def test_constructor_creates_nothing(tmp_path: Path) -> None:
    builder(FakeLocal())
    assert list(tmp_path.iterdir()) == []


def test_inventory_is_sorted_tracked_files(repo: Path) -> None:
    assert _paths(repo) == [".gitignore", "app/store.py", "web/view.ts"]


def test_untracked_nonignored_files_are_included(repo: Path) -> None:
    write(repo, {"new.md": "# hi\n"})
    assert "new.md" in _paths(repo)


def test_ignored_files_are_excluded(repo: Path) -> None:
    write(repo, {"debug.log": "noise\n"})
    assert "debug.log" not in _paths(repo)


def test_managed_artifacts_are_excluded(repo: Path) -> None:
    (repo / ".gitignore").write_text("")
    write(repo, {".agentstack/briefs/t1.md": "brief\n"})
    assert not any(p.startswith(".agentstack/") for p in _paths(repo))


def test_deleted_tracked_file_is_not_mapped(repo: Path) -> None:
    (repo / "web" / "view.ts").unlink()
    assert "web/view.ts" not in _paths(repo)


def test_map_records_symbols_and_purpose(repo: Path) -> None:
    store = _file(repo, "app/store.py")
    assert ([s.name for s in store.symbols], store.purpose) == (
        ["Store", "Store.load"],
        "Handles the module's main logic.",
    )


def test_complete_map_with_working_local_service(repo: Path) -> None:
    assert builder(FakeLocal()).build(repo, deadline=later(), persist=False).complete


def test_snapshot_is_deterministic(repo: Path) -> None:
    first = builder(FakeLocal()).build(repo, deadline=later(), persist=False)
    second = builder(FakeLocal()).build(repo, deadline=later(), persist=False)
    assert first.snapshot_id == second.snapshot_id


def test_snapshot_id_changes_with_content(repo: Path) -> None:
    first = builder(FakeLocal()).build(repo, deadline=later(), persist=False)
    write(repo, {"web/view.ts": "export class View {\n  hide() {}\n}\n"})
    second = builder(FakeLocal()).build(repo, deadline=later(), persist=False)
    assert first.snapshot_id != second.snapshot_id


def test_reported_local_usage_is_summed(repo: Path) -> None:
    usage = builder(FakeLocal()).build(repo, deadline=later(), persist=False).local_usage
    assert (usage.method, usage.input_tokens) == ("reported", 30)


def test_model_down_marks_map_incomplete(repo: Path) -> None:
    local = FakeLocal(error=RuntimeError("down"))
    assert not builder(local).build(repo, deadline=later(), persist=False).complete


def test_model_down_usage_is_unknown(repo: Path) -> None:
    local = FakeLocal(error=RuntimeError("down"))
    usage = builder(local).build(repo, deadline=later(), persist=False).local_usage
    assert usage.method == "unknown"


def test_model_down_is_reported_as_fallback(repo: Path) -> None:
    local = FakeLocal(error=RuntimeError("down"))
    warnings = builder(local).build(repo, deadline=later(), persist=False).warnings
    assert "3 purposes use the deterministic fallback (local text service failed)" in warnings


def test_missing_local_service_makes_no_calls(repo: Path) -> None:
    usage = builder(None).build(repo, deadline=later(), persist=False).local_usage
    assert usage.method == "no_calls"


def test_persisted_cache_holds_no_source_body(repo: Path) -> None:
    snapshot = builder(FakeLocal(error=RuntimeError("down"))).build(
        repo, deadline=later(), persist=True
    )
    cache = repo / ".agentstack" / "cache" / f"repomap-{snapshot.base_commit}.json"
    assert SENTINEL not in cache.read_text()


def test_binary_file_is_uninspected_with_real_digest(repo: Path) -> None:
    write(repo, {"logo.png": b"\x89PNG\x00\x01\x02"})
    logo = _file(repo, "logo.png")
    assert (logo.parser, logo.skipped_reason, logo.content_sha256 is not None) == (
        "uninspected",
        "binary file",
        True,
    )


def test_oversize_file_is_uninspected_without_digest(repo: Path) -> None:
    write(repo, {"big.txt": "x" * 2000})
    big = _file(repo, "big.txt", limits=ContextLimits(max_file_bytes=1000))
    assert (big.skipped_reason, big.content_sha256) == (
        "file exceeds the per-file byte limit",
        None,
    )


def test_total_byte_limit_stops_reading(repo: Path) -> None:
    snapshot = builder(FakeLocal(), limits=ContextLimits(max_total_bytes=40)).build(
        repo, deadline=later(), persist=False
    )
    assert "total byte limit reached" in {f.skipped_reason for f in snapshot.files}


def test_file_count_limit_marks_map_incomplete(repo: Path) -> None:
    snapshot = builder(FakeLocal(), limits=ContextLimits(max_files=2)).build(
        repo, deadline=later(), persist=False
    )
    assert (len(snapshot.files), snapshot.complete) == (2, False)


def test_internal_symlink_is_not_followed(repo: Path) -> None:
    (repo / "alias.py").symlink_to(repo / "app" / "store.py")
    assert _file(repo, "alias.py").skipped_reason == "symlink inside the repository (not followed)"


def test_outside_symlink_is_refused(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("outside\n")
    (repo / "leak.txt").symlink_to(tmp_path / "secret.txt")
    assert _file(repo, "leak.txt").skipped_reason == "symlink outside the repository"


def test_outside_symlink_content_is_never_read(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("outside\n")
    (repo / "leak.txt").symlink_to(tmp_path / "secret.txt")
    local = FakeLocal()
    builder(local).build(repo, deadline=later(), persist=False)
    assert all("outside" not in str(call["text"]) for call in local.calls)


def test_subdirectory_root_is_refused(repo: Path) -> None:
    with pytest.raises(RepositoryMapError):
        builder().build(repo / "app", deadline=later(), persist=False)


def test_non_repository_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RepositoryMapError):
        builder().build(tmp_path, deadline=later(), persist=False)


def test_missing_root_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RepositoryMapError):
        builder().build(tmp_path / "nope", deadline=later(), persist=False)


def test_unborn_head_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "empty"
    repo.mkdir()
    run_git(repo, "init", "-q")
    with pytest.raises(RepositoryMapError):
        builder().build(repo, deadline=later(), persist=False)


def test_expired_deadline_is_refused_before_inventory(repo: Path) -> None:
    with pytest.raises(RepositoryMapError):
        builder().build(repo, deadline=time.monotonic(), persist=False)


def test_deadline_during_build_leaves_rest_uninspected(repo: Path) -> None:
    local = FakeLocal(delay_s=0.5)
    snapshot = builder(local).build(repo, deadline=later(0.3), persist=False)
    assert (snapshot.files[-1].skipped_reason, snapshot.complete) == ("deadline reached", False)


def test_symlinked_root_resolves_to_canonical_path(repo: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(repo)
    snapshot = builder(FakeLocal()).build(alias, deadline=later(), persist=False)
    assert snapshot.repo_root == repo.resolve()


def test_map_json_round_trips(repo: Path) -> None:
    snapshot = builder(FakeLocal()).build(repo, deadline=later(), persist=False)
    assert json.loads(snapshot.model_dump_json())["snapshot_id"] == snapshot.snapshot_id
