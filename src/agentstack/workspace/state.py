"""`JsonTaskStore`: project-local task state in `.agentstack/state.json`.

Writes take an interprocess lock, re-read the file, change one task and replace the file
atomically (temp file + fsync + rename), so concurrent writers never lose each other's tasks
and an interrupted write leaves the previous valid state in place.
"""

import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from agentstack.contracts import TaskRecord
from agentstack.workspace.errors import StateError, WorkspaceError, validate_task_id
from agentstack.workspace.locking import FileLock

STATE_VERSION = 1


def managed_dir(project_dir: Path) -> Path:
    """Return the canonical `.agentstack` directory of a project; refuse symlink escapes."""
    root = project_dir.resolve()
    managed = root / ".agentstack"
    if managed.is_symlink() or (managed.exists() and managed.resolve().parent != root):
        raise StateError(".agentstack must be a real directory inside the project")
    return managed


class JsonTaskStore:
    """Task state for one project. Satisfies `contracts.TaskStore`."""

    def __init__(self, project_dir: Path, lock_timeout_s: float = 10.0) -> None:
        self._project = project_dir
        self._lock_timeout_s = lock_timeout_s

    def _paths(self) -> tuple[Path, Path, Path]:
        directory = managed_dir(self._project)
        return directory, directory / "state.json", directory / "state.lock"

    def _read(self, state_file: Path) -> dict[str, object]:
        if not state_file.is_file():
            return {}
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            tasks = data["tasks"]
            if data["version"] != STATE_VERSION or not isinstance(tasks, dict):
                raise ValueError("unsupported state layout")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise StateError(f"state file is unreadable: {exc}") from exc
        return dict(tasks)

    def _write(self, directory: Path, state_file: Path, tasks: dict[str, object]) -> None:
        payload = json.dumps({"version": STATE_VERSION, "tasks": tasks}, indent=1, sort_keys=True)
        fd, tmp = tempfile.mkstemp(prefix="state.", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, state_file)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def put(self, record: TaskRecord) -> None:
        """Persist `record`, keeping every other task as it is on disk right now."""
        validate_task_id(record.id)
        directory, state_file, lock_file = self._paths()
        directory.mkdir(parents=True, exist_ok=True)
        with FileLock(lock_file, self._lock_timeout_s):
            tasks = self._read(state_file)
            tasks[record.id] = json.loads(record.model_dump_json())
            self._write(directory, state_file, tasks)

    def get(self, task_id: str) -> TaskRecord:
        """Return one task; raises KeyError if unknown (the id is validated, never a path)."""
        try:
            validate_task_id(task_id)
        except WorkspaceError:
            raise KeyError(task_id) from None
        _, state_file, _ = self._paths()
        raw = self._read(state_file).get(task_id)
        if raw is None:
            raise KeyError(task_id)
        return self._load(raw)

    def list(self) -> Sequence[TaskRecord]:
        """Return all tasks, newest first."""
        _, state_file, _ = self._paths()
        records = [self._load(raw) for raw in self._read(state_file).values()]
        return sorted(records, key=lambda r: (r.created_at, r.id), reverse=True)

    @staticmethod
    def _load(raw: object) -> TaskRecord:
        try:
            return TaskRecord.model_validate(raw)
        except ValidationError as exc:
            raise StateError(
                f"state holds an invalid task record: {exc.error_count()} errors"
            ) from exc
