"""Pure bounded onboarding plans preserve existing project content/settings."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from agentstack.onboarding.init import ProjectInitializer
from agentstack.onboarding.init_content import BEGIN, END
from agentstack.onboarding.init_io import InitError


def test_plan_is_pure_and_contains_no_unconfirmed_verify(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts="-q"\n[tool.ruff]\n'
    )
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    plan = ProjectInitializer().plan(tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert plan.suggested_verify == "pytest -q && ruff check ."
    config = next(c for c in plan.changes if c.path == "agentstack.yaml")
    assert yaml.safe_load(config.content) == {}


def test_confirmed_verify_is_the_only_fresh_config_key(tmp_path: Path) -> None:
    plan = ProjectInitializer().plan(tmp_path, verify="test -f result.txt")
    config = next(c for c in plan.changes if c.path == "agentstack.yaml")
    assert yaml.safe_load(config.content) == {"verify": "test -f result.txt"}


def test_existing_config_is_preserved_byte_for_byte(tmp_path: Path) -> None:
    content = "# my settings\nverify: make test\nprivacy:\n  local_only: [private/**]\n"
    (tmp_path / "agentstack.yaml").write_text(content)
    init = ProjectInitializer()
    plan = init.plan(tmp_path, verify="not my command")
    init.apply(plan)
    assert (tmp_path / "agentstack.yaml").read_text() == content
    assert plan.initialized is True
    assert "existing verify configuration was preserved" in plan.warnings


def test_existing_conventions_and_foreign_link_are_preserved(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("private outside convention")
    (root / "AGENTS.md").write_text("Custom project rule.\n")
    (root / "CLAUDE.md").write_text("My Claude instructions.\n")
    (root / "GEMINI.md").symlink_to(outside)
    init = ProjectInitializer()
    init.apply(init.plan(root))
    assert (root / "AGENTS.md").read_text().startswith("Custom project rule.\n")
    assert (root / "CLAUDE.md").read_text() == "My Claude instructions.\n"
    assert (root / "GEMINI.md").is_symlink()
    assert (root / "GEMINI.md").readlink() == outside
    assert outside.read_text() == "private outside convention"


def test_managed_section_refresh_preserves_outside_bytes(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(f"prefix\n{BEGIN}\nold\n{END}\nsuffix\n")
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    result = (tmp_path / "AGENTS.md").read_text()
    assert result.startswith("prefix\n")
    assert result.endswith("\nsuffix\n")
    assert result.count(BEGIN) == 1
    assert "old\n" not in result


@pytest.mark.parametrize("content", [BEGIN, END, f"{BEGIN}{BEGIN}{END}", f"{END}{BEGIN}"])
def test_malformed_managed_markers_fail_without_writes(tmp_path: Path, content: str) -> None:
    (tmp_path / "AGENTS.md").write_text(content)
    with pytest.raises(InitError, match="markers"):
        ProjectInitializer().plan(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["AGENTS.md"]


def test_mcp_config_uses_actual_envelope_and_preserves_settings(tmp_path: Path) -> None:
    settings = {
        "mcpServers": {"other": {"command": "other", "args": ["serve"]}},
        "custom": {"enabled": True},
    }
    (tmp_path / ".mcp.json").write_text(json.dumps(settings))
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    result = json.loads((tmp_path / ".mcp.json").read_text())
    assert result["mcpServers"]["other"] == settings["mcpServers"]["other"]
    assert result["custom"] == settings["custom"]
    assert result["mcpServers"]["director"] == {
        "type": "stdio",
        "command": "agentstack",
        "args": ["mcp"],
    }


def test_existing_director_configuration_keeps_its_custom_environment(tmp_path: Path) -> None:
    content = (
        '{"mcpServers":{"director":{"command":"agentstack","args":["mcp"],'
        '"env":{"CUSTOM":"value"}}}}'
    )
    (tmp_path / ".mcp.json").write_text(content)
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    assert (tmp_path / ".mcp.json").read_text() == content


@pytest.mark.parametrize(
    "settings",
    [{"mcpServers": []}, {"mcpServers": {"director": {"command": "foreign", "args": ["mcp"]}}}],
)
def test_invalid_or_foreign_mcp_configuration_is_not_overwritten(
    tmp_path: Path, settings: dict[str, object]
) -> None:
    content = json.dumps(settings)
    (tmp_path / ".mcp.json").write_text(content)
    with pytest.raises(InitError, match=r"server|director"):
        ProjectInitializer().plan(tmp_path)
    assert (tmp_path / ".mcp.json").read_text() == content


def test_ignore_rule_is_effective_after_existing_negations(tmp_path: Path) -> None:
    content = ".agentstack/\n!.agentstack/\n"
    (tmp_path / ".gitignore").write_text(content)
    init = ProjectInitializer()
    init.apply(init.plan(tmp_path))
    assert (tmp_path / ".gitignore").read_text() == content + "/.agentstack/\n"


def test_manifest_detection_never_executes_project_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "touch PWNED"}}))
    (tmp_path / "conftest.py").write_text("raise RuntimeError('project imported')")

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("initialization executed a project command")

    monkeypatch.setattr(subprocess, "run", forbidden)
    plan = ProjectInitializer().plan(tmp_path)
    assert plan.verify_candidates == ["npm test"]
    assert not (tmp_path / "PWNED").exists()


@pytest.mark.parametrize(
    ("manifest", "content", "expected"),
    [
        ("Cargo.toml", "[package]\nname='a'", "cargo test"),
        ("go.mod", "module a", "go test ./..."),
        ("Makefile", "test:\n\tfalse", "make test"),
    ],
)
def test_other_manifest_suggestions(
    tmp_path: Path, manifest: str, content: str, expected: str
) -> None:
    (tmp_path / manifest).write_text(content)
    assert ProjectInitializer().plan(tmp_path).verify_candidates == [expected]


def test_uv_lock_chooses_project_local_python_commands(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (tmp_path / "uv.lock").write_text("version=1\n")
    assert ProjectInitializer().plan(tmp_path).suggested_verify == "uv run pytest -q"


def test_malformed_metadata_is_labeled_without_echoing_input(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("PRIVATE-CONTENT invalid [")
    plan = ProjectInitializer().plan(tmp_path)
    assert plan.verify_candidates == []
    assert "PRIVATE-CONTENT" not in str(plan.warnings)
    assert "could not be parsed" in plan.warnings[0]


def test_invalid_project_config_does_not_leak_raw_values(tmp_path: Path) -> None:
    (tmp_path / "agentstack.yaml").write_text("unknown_secret: PRIVATE-CONTENT\n")
    with pytest.raises(InitError, match="configuration is invalid") as caught:
        ProjectInitializer().plan(tmp_path)
    assert "PRIVATE-CONTENT" not in str(caught.value)
