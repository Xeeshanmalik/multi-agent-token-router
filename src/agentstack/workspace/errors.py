"""Errors raised by the workspace package, plus task-id validation."""

import re


class WorkspaceError(RuntimeError):
    """A workspace or state operation was refused; the message says why."""


class MergeConflictError(WorkspaceError):
    """Merging a task branch conflicted; the source checkout was restored."""


class StateError(WorkspaceError):
    """The state file is unreadable, or its lock could not be taken in time."""


_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def validate_task_id(task_id: str) -> str:
    """Return `task_id` if it is a safe path and branch component, else raise WorkspaceError."""
    if not _TASK_ID.fullmatch(task_id) or ".." in task_id or task_id.endswith((".", ".lock")):
        raise WorkspaceError(f"invalid task id: {task_id!r}")
    return task_id
