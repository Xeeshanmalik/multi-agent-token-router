"""Valid TOML with malformed verify metadata cannot crash or execute project commands."""

import subprocess
from pathlib import Path

import pytest

from agentstack.onboarding.init import ProjectInitializer


@pytest.mark.parametrize(
    "content",
    [
        "project = 'PRIVATE-WRONG-SHAPE'\n",
        "project = ['PRIVATE-WRONG-SHAPE']\n",
        "tool = 'PRIVATE-WRONG-SHAPE'\n",
        "dependency-groups = 'PRIVATE-WRONG-SHAPE'\n",
        "[project]\ndependencies = 'PRIVATE-WRONG-SHAPE'\n",
        "[project]\ndependencies = [42]\n",
        "[dependency-groups]\ndev = 'PRIVATE-WRONG-SHAPE'\n",
        "[dependency-groups]\ndev = [42]\n",
        "[dependency-groups]\ndev = [{include-group = 42}]\n",
        "[dependency-groups]\ndev = [{unexpected = 'PRIVATE-WRONG-SHAPE'}]\n",
        "[tool]\npytest = 'PRIVATE-WRONG-SHAPE'\n",
        "[tool]\nruff = ['PRIVATE-WRONG-SHAPE']\n",
    ],
)
def test_malformed_python_metadata_is_labeled_without_execution_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(content)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("manifest inspection executed a command")

    monkeypatch.setattr(subprocess, "run", forbidden)
    plan = ProjectInitializer().plan(tmp_path)
    assert plan.verify_candidates == []
    assert plan.suggested_verify is None
    assert plan.warnings == ["pyproject.toml has invalid verify metadata; suggestions skipped"]
    assert "PRIVATE-WRONG-SHAPE" not in str(plan.warnings)
    assert list(tmp_path.iterdir()) == [manifest]
    assert manifest.read_text() == content


def test_valid_dependency_groups_include_markers_without_false_name_matches(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\ndependencies = ['not-pytest>=1', 'ruffian>=1']\n"
        "[dependency-groups]\npytest = ['unrelated>=1']\n"
        "dev = [{include-group='checks'}]\nchecks = ['PyTest>=8', 'ruff>=0.6']\n"
    )
    plan = ProjectInitializer().plan(tmp_path)
    assert plan.verify_candidates == ["pytest -q && ruff check ."]
    assert plan.warnings == []


def test_malformed_python_shape_does_not_hide_independent_javascript_suggestion(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text("project = 'wrong shape'\n")
    (tmp_path / "package.json").write_text('{"scripts":{"test":"do not execute"}}')
    plan = ProjectInitializer().plan(tmp_path)
    assert plan.verify_candidates == ["npm test"]
    assert len(plan.warnings) == 1


def test_group_names_and_unrelated_dependency_names_do_not_invent_python_tools(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\ndependencies = ['not-pytest>=1', 'ruffian>=1']\n"
        "[dependency-groups]\npytest = ['unrelated>=1']\nruff = []\n"
    )
    assert ProjectInitializer().plan(tmp_path).verify_candidates == []
