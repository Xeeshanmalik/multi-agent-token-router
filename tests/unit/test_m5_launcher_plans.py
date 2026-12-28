"""Launcher generation is quoted, project-local, idempotent and never executes GUI tools."""

import os
import shlex
from pathlib import Path

import pytest

from agentstack.onboarding.init_io import InitError
from agentstack.onboarding.launchers import LauncherInstaller


def test_launchers_are_project_local_executable_and_idempotent(tmp_path: Path) -> None:
    installer = LauncherInstaller()
    plan = installer.plan(tmp_path)
    assert not (tmp_path / ".agentstack").exists()
    result = installer.apply(plan)
    assert len(result.written) == 2
    assert all(path.startswith(".agentstack/launchers/") for path in result.written)
    for path in result.written:
        assert (tmp_path / path).stat().st_mode & 0o100
    assert installer.apply(installer.plan(tmp_path)).written == []


@pytest.mark.parametrize(
    "command",
    [
        "agentstack",
        "/Applications/My Tools/agentstack",
        "/Applications/a'$(touch PWNED)/agentstack",
    ],
)
def test_launcher_executable_and_folder_are_passed_as_data(tmp_path: Path, command: str) -> None:
    plan = LauncherInstaller().plan(tmp_path, command=command)
    for change in plan.changes:
        assert change.content is not None
        line = next(
            line for line in change.content.splitlines() if line.startswith("/usr/bin/osascript - ")
        )
        args = shlex.split(line.split(" <<", 1)[0])
        assert args == ["/usr/bin/osascript", "-", command, "$1"]
        assert "quoted form of executablePath" in change.content
        assert "quoted form of repositoryPath" in change.content
        assert 'tell application "Terminal"' in change.content
        assert 'if [ "$#" -ne 1 ]' in change.content
        assert 'if [ ! -d "$1" ]' in change.content
    assert not (tmp_path / "PWNED").exists()


@pytest.mark.parametrize("command", ["", "bad\ncommand", "bad\0command"])
def test_launcher_rejects_invalid_executable_without_writes(tmp_path: Path, command: str) -> None:
    with pytest.raises(InitError, match="bounded single path"):
        LauncherInstaller().plan(tmp_path, command=command)
    assert list(tmp_path.iterdir()) == []


def test_custom_launcher_is_preserved(tmp_path: Path) -> None:
    directory = tmp_path / ".agentstack/launchers"
    directory.mkdir(parents=True)
    custom = directory / "raycast-agentstack.sh"
    custom.write_text("#!/bin/sh\necho custom\n")
    installer = LauncherInstaller()
    result = installer.apply(installer.plan(tmp_path))
    assert custom.read_text() == "#!/bin/sh\necho custom\n"
    assert ".agentstack/launchers/raycast-agentstack.sh" in result.preserved


def test_nonexecutable_generated_launcher_is_repaired(tmp_path: Path) -> None:
    installer = LauncherInstaller()
    result = installer.apply(installer.plan(tmp_path))
    target = tmp_path / result.written[0]
    target.chmod(0o600)
    installer.apply(installer.plan(tmp_path))
    assert target.stat().st_mode & 0o100


def test_launcher_parent_swap_cannot_redirect_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / ".agentstack/launchers"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    installer = LauncherInstaller()
    plan = installer.plan(tmp_path)
    real_open = os.open
    swapped = False

    def race(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if str(path).startswith(".agentstack-init-") and not swapped:
            swapped = True
            directory.rename(directory.with_name("old-launchers"))
            directory.symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", race)
    with pytest.raises(InitError, match="did not complete"):
        installer.apply(plan)
    assert list(outside.iterdir()) == []
