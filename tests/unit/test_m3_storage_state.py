"""JsonTaskStore: round trips, locking across processes, atomic writes and path safety."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_m3_storage_factories import make_record

from agentstack.workspace.errors import StateError, WorkspaceError, validate_task_id
from agentstack.workspace.locking import FileLock
from agentstack.workspace.state import JsonTaskStore


def test_put_get_roundtrip(tmp_path: Path) -> None:
    store = JsonTaskStore(tmp_path)
    record = make_record("a1")
    store.put(record)
    assert store.get("a1") == record


def test_get_unknown_task_raises_key_error(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        JsonTaskStore(tmp_path).get("nope")


def test_get_with_traversal_id_raises_key_error_not_a_path_probe(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        JsonTaskStore(tmp_path).get("../../etc/passwd")


def test_list_is_newest_first(tmp_path: Path) -> None:
    store = JsonTaskStore(tmp_path)
    store.put(make_record("old", minutes=0))
    store.put(make_record("new", minutes=5))
    assert [r.id for r in store.list()] == ["new", "old"]


def test_put_replaces_only_that_task(tmp_path: Path) -> None:
    store = JsonTaskStore(tmp_path)
    store.put(make_record("a", max_usd=1.0))
    store.put(make_record("b"))
    store.put(make_record("a", max_usd=2.0))
    assert store.get("a").max_usd == 2.0
    assert store.get("b").max_usd == 3.0


@pytest.mark.parametrize("bad", ["", "../x", "a/b", ".hidden", "x..y", "a b", "x" * 80, "t.lock"])
def test_invalid_task_ids_are_rejected(bad: str) -> None:
    with pytest.raises(WorkspaceError):
        validate_task_id(bad)


def test_put_rejects_invalid_id(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError):
        JsonTaskStore(tmp_path).put(make_record("../evil"))


def test_symlinked_agentstack_dir_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".agentstack").symlink_to(outside)
    with pytest.raises(StateError):
        JsonTaskStore(project).put(make_record("a"))
    assert list(outside.iterdir()) == []


def test_interrupted_write_keeps_previous_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonTaskStore(tmp_path)
    store.put(make_record("a", max_usd=1.0))

    def boom(src: str, dst: Path) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk gone"):
        store.put(make_record("a", max_usd=2.0))
    monkeypatch.undo()
    assert store.get("a").max_usd == 1.0
    assert [p.name for p in (tmp_path / ".agentstack").glob("*.tmp")] == []


def test_corrupt_state_raises_and_is_not_overwritten(tmp_path: Path) -> None:
    store = JsonTaskStore(tmp_path)
    store.put(make_record("a"))
    state = tmp_path / ".agentstack" / "state.json"
    state.write_text("{not json")
    with pytest.raises(StateError):
        store.put(make_record("b"))
    assert state.read_text() == "{not json"


def test_lock_wait_is_bounded(tmp_path: Path) -> None:
    lock_path = tmp_path / "x.lock"
    with (
        FileLock(lock_path),
        pytest.raises(StateError, match="timed out"),
        FileLock(lock_path, timeout_s=0.2),
    ):
        pass


_WRITER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from test_m3_storage_factories import make_record
from agentstack.workspace.state import JsonTaskStore
store = JsonTaskStore(Path(sys.argv[1]))
for i in range(15):
    store.put(make_record(f"{sys.argv[2]}-{i}"))
"""


def test_concurrent_processes_do_not_lose_each_others_tasks(tmp_path: Path) -> None:
    here = str(Path(__file__).parent)
    procs = [
        subprocess.Popen([sys.executable, "-c", _WRITER, str(tmp_path), name, here])  # noqa: S603
        for name in ("p", "q", "r")
    ]
    assert [p.wait(timeout=120) for p in procs] == [0, 0, 0]
    ids = {r.id for r in JsonTaskStore(tmp_path).list()}
    assert ids == {f"{n}-{i}" for n in "pqr" for i in range(15)}
    json.loads((tmp_path / ".agentstack" / "state.json").read_text())
