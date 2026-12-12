"""Mapping inventory opts into the coordinator's bounded safe Git capture."""

import subprocess
from pathlib import Path

import pytest

from agentstack.context import map_inventory
from agentstack.context.map_errors import RepositoryMapError
from agentstack.workspace.errors import WorkspaceError


def test_inventory_uses_safe_git_with_a_hard_output_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_git(
        cwd: Path, *args: str, timeout_s: float, max_output_bytes: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert args[0] == "--no-optional-locks"
        assert 0 < timeout_s <= map_inventory.DEFAULT_GIT_TIMEOUT_S
        assert max_output_bytes == 8 << 20
        return subprocess.CompletedProcess(args, 0, "a.py\0", "")

    monkeypatch.setattr(map_inventory, "git", fake_git)
    assert map_inventory.list_paths(tmp_path, None) == (["a.py"], [])


def test_inventory_output_limit_failure_never_returns_a_partial_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_git(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise WorkspaceError("output limit reached")

    monkeypatch.setattr(map_inventory, "git", fake_git)
    with pytest.raises(RepositoryMapError, match="output limit reached"):
        map_inventory.list_paths(tmp_path, None)
