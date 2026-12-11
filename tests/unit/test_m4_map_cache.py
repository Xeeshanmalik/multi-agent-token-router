"""Incremental cache: reuse only for unchanged content and identities; never stale context."""

import json
import os
from pathlib import Path

import pytest
from test_m4_map_support import (
    FakeLocal,
    builder,
    isolated_git_config,  # noqa: F401 - autouse fixture
    later,
    make_repo,
    run_git,
    snapshot_tree,
    write,
)

from agentstack.context import repomap
from agentstack.contracts import RepositoryMap

FILES: dict[str, str | bytes] = {
    "a.py": "def alpha():\n    return 1\n",
    "b.py": "def beta():\n    return 2\n",
    "c.ts": "export function gamma() {}\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo", FILES)


def _build(repo: Path, local: FakeLocal, *, persist: bool = True) -> RepositoryMap:
    return builder(local).build(repo, deadline=later(), persist=persist)


def _summarized(local: FakeLocal) -> list[str]:
    return [str(call["text"]).split("Path: ")[1].split("\n")[0] for call in local.calls]


def _cache_file(repo: Path) -> Path:
    return next((repo / ".agentstack" / "cache").glob("repomap-*.json"))


def test_persist_writes_versioned_cache_for_head(repo: Path) -> None:
    snapshot = _build(repo, FakeLocal())
    document = json.loads(_cache_file(repo).read_text())
    assert (_cache_file(repo).name, document["version"]) == (
        f"repomap-{snapshot.base_commit}.json",
        1,
    )


def test_cache_hit_calls_no_summarizer(repo: Path) -> None:
    _build(repo, FakeLocal())
    second = FakeLocal()
    _build(repo, second)
    assert second.calls == []


def test_cache_hit_reports_no_calls_usage(repo: Path) -> None:
    _build(repo, FakeLocal())
    assert _build(repo, FakeLocal()).local_usage.method == "no_calls"


def test_one_changed_file_is_the_only_one_resummarized(repo: Path) -> None:
    _build(repo, FakeLocal())
    write(repo, {"b.py": "def beta():\n    return 3\n"})
    second = FakeLocal()
    _build(repo, second)
    assert _summarized(second) == ["b.py"]


def test_same_head_edit_updates_symbols(repo: Path) -> None:
    _build(repo, FakeLocal())
    write(repo, {"a.py": "def renamed():\n    return 1\n"})
    a = next(f for f in _build(repo, FakeLocal()).files if f.path == "a.py")
    assert [s.name for s in a.symbols] == ["renamed"]


def test_equal_size_edit_with_restored_mtime_is_detected(repo: Path) -> None:
    _build(repo, FakeLocal())
    path = repo / "a.py"
    before = path.stat()
    path.write_text("def alphb():\n    return 1\n")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    second = FakeLocal()
    _build(repo, second)
    assert _summarized(second) == ["a.py"]


def test_new_untracked_file_is_summarized(repo: Path) -> None:
    _build(repo, FakeLocal())
    write(repo, {"d.py": "def delta():\n    pass\n"})
    second = FakeLocal()
    _build(repo, second)
    assert _summarized(second) == ["d.py"]


def test_renamed_file_is_not_reused_under_old_path(repo: Path) -> None:
    _build(repo, FakeLocal())
    run_git(repo, "mv", "b.py", "bee.py")
    paths = [f.path for f in _build(repo, FakeLocal()).files]
    assert ("b.py" in paths, "bee.py" in paths) == (False, True)


def test_deleted_file_disappears_from_cached_map(repo: Path) -> None:
    _build(repo, FakeLocal())
    (repo / "c.ts").unlink()
    assert "c.ts" not in [f.path for f in _build(repo, FakeLocal()).files]


def test_summarizer_identity_change_resummarizes_everything(repo: Path) -> None:
    _build(repo, FakeLocal())
    second = FakeLocal(identity="fake-local/2")
    _build(repo, second)
    assert sorted(_summarized(second)) == ["a.py", "b.py", "c.ts"]


def test_fallback_purposes_are_regenerated_when_model_returns(repo: Path) -> None:
    _build(repo, FakeLocal(error=RuntimeError("down")))
    second = FakeLocal()
    _build(repo, second)
    assert len(second.calls) == 3


def test_parser_identity_change_reparses(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _build(repo, FakeLocal())
    parsed: list[str] = []
    real = repomap.parse_file
    monkeypatch.setattr(repomap, "parser_identity", lambda: "parser/2")
    monkeypatch.setattr(repomap, "parse_file", lambda p, d: parsed.append(p) or real(p, d))
    _build(repo, FakeLocal())
    assert sorted(parsed) == ["a.py", "b.py", "c.ts"]


def test_corrupt_cache_is_ignored_with_warning(repo: Path) -> None:
    _build(repo, FakeLocal())
    _cache_file(repo).write_text("{not json")
    snapshot = _build(repo, FakeLocal(), persist=False)
    assert "repository map cache ignored: corrupt or unsupported" in snapshot.warnings


def test_tampered_cache_fails_checksum(repo: Path) -> None:
    _build(repo, FakeLocal())
    document = json.loads(_cache_file(repo).read_text())
    document["files"][0]["purpose"] = "tampered"
    _cache_file(repo).write_text(json.dumps(document))
    second = FakeLocal()
    snapshot = _build(repo, second, persist=False)
    assert (
        "repository map cache ignored: checksum mismatch" in snapshot.warnings,
        len(second.calls),
    ) == (
        True,
        3,
    )


def test_cache_for_other_head_is_not_used(repo: Path) -> None:
    first = _build(repo, FakeLocal())
    write(repo, {"e.py": "x = 1\n"})
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "next")
    old = repo / ".agentstack" / "cache" / f"repomap-{first.base_commit}.json"
    head = run_git(repo, "rev-parse", "HEAD").strip()
    old.rename(old.with_name(f"repomap-{head}.json"))
    snapshot = _build(repo, FakeLocal(), persist=False)
    assert "repository map cache ignored: written for another HEAD" in snapshot.warnings


def test_symlinked_cache_root_is_not_written_through(repo: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / ".agentstack").symlink_to(elsewhere)
    snapshot = _build(repo, FakeLocal())
    assert (list(elsewhere.iterdir()), snapshot.warnings[-1]) == (
        [],
        "repository map cache not written: unsafe or unwritable cache directory",
    )


def test_symlinked_cache_file_is_ignored(repo: Path, tmp_path: Path) -> None:
    first = _build(repo, FakeLocal())
    target = _cache_file(repo)
    moved = tmp_path / "moved.json"
    target.rename(moved)
    target.symlink_to(moved)
    snapshot = _build(repo, FakeLocal(), persist=False)
    assert snapshot.base_commit == first.base_commit
    assert "repository map cache ignored: unsafe or unreadable cache path" in snapshot.warnings


def test_persist_false_leaves_filesystem_unchanged(repo: Path) -> None:
    before = snapshot_tree(repo)
    _build(repo, FakeLocal(), persist=False)
    assert snapshot_tree(repo) == before


def test_persist_false_with_existing_cache_writes_nothing(repo: Path) -> None:
    _build(repo, FakeLocal())
    write(repo, {"a.py": "def changed():\n    pass\n"})
    before = snapshot_tree(repo)
    _build(repo, FakeLocal(), persist=False)
    assert snapshot_tree(repo) == before


def test_cache_write_leaves_no_temp_files(repo: Path) -> None:
    _build(repo, FakeLocal())
    _build(repo, FakeLocal())
    names = [p.name for p in (repo / ".agentstack" / "cache").iterdir()]
    assert names == [f"repomap-{run_git(repo, 'rev-parse', 'HEAD').strip()}.json"]


def test_secret_like_symbol_metadata_is_redacted_before_persisting(repo: Path) -> None:
    key = "AKIA" + "Q" * 16
    write(repo, {"secret_name.py": f"class {key}:\n    pass\n"})
    snapshot = _build(repo, FakeLocal())
    symbol_file = next(f for f in snapshot.files if f.path == "secret_name.py")
    assert symbol_file.symbols[0].name == "[REDACTED]"
    assert key not in _cache_file(repo).read_text()
