from pathlib import Path

import pytest
from pydantic import ValidationError

from agentstack.config import (
    Config,
    ConfigError,
    EngineName,
    GpuMode,
    deep_merge,
    load_config,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_match_spec() -> None:
    cfg = Config()
    assert cfg.gpu is GpuMode.AUTO
    assert cfg.engine is EngineName.AUTO
    assert cfg.routing.ladder == ["local", "codex", "claude"]
    assert cfg.routing.lateral == {"codex": "google", "google": "codex", "claude": "codex"}
    assert cfg.budgets.usd_per_day.claude == 15
    assert cfg.reasoning_effort.tier1 == "low"
    assert cfg.telemetry.store_text is False


def test_unknown_key_rejected() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"routing": {"ladderr": ["local"]}})


def test_invalid_enum_rejected() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"gpu": "rocm"})


def test_lateral_to_self_rejected() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"routing": {"lateral": {"codex": "codex"}}})


def test_duplicate_ladder_rejected() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"routing": {"ladder": ["local", "local"]}})


def test_dangerous_claude_mode_needs_opt_in() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"agents": {"claude": {"permission_mode": "bypassPermissions"}}})


def test_dangerous_codex_sandbox_needs_opt_in() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"agents": {"codex": {"sandbox": "danger-full-access"}}})


def test_dangerous_mode_allowed_with_opt_in() -> None:
    cfg = Config.model_validate(
        {"agents": {"codex": {"sandbox": "danger-full-access", "allow_dangerous": True}}}
    )
    assert cfg.agents.codex.sandbox == "danger-full-access"


def test_max_concurrency_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"local": {"max_concurrency": 0}})


def test_deep_merge_recurses_and_overrides() -> None:
    base = {"a": {"x": 1, "y": 2}, "b": 1}
    merged = deep_merge(base, {"a": {"y": 3}, "c": 4})
    assert merged == {"a": {"x": 1, "y": 3}, "b": 1, "c": 4}
    assert base == {"a": {"x": 1, "y": 2}, "b": 1}


def test_precedence_flags_over_project_over_global(tmp_path: Path) -> None:
    global_cfg = _write(tmp_path / "home" / "config.yaml", "gpu: cuda\nconfirm_above_usd: 5\n")
    project = tmp_path / "repo"
    _write(
        project / "agentstack.yaml",
        "gpu: mlx\nbudgets:\n  usd_per_day: {claude: 1, codex: 2, google: 3}\n",
    )
    cfg = load_config(project, overrides={"gpu": "none"}, global_path=global_cfg)
    assert cfg.gpu is GpuMode.NONE
    assert cfg.confirm_above_usd == 5
    assert cfg.budgets.usd_per_day.codex == 2
    assert cfg.budgets.calls_per_hour.claude == 40


def test_missing_files_give_defaults(tmp_path: Path) -> None:
    cfg = load_config(tmp_path, global_path=tmp_path / "absent.yaml")
    assert cfg == Config()


def test_empty_file_gives_defaults(tmp_path: Path) -> None:
    _write(tmp_path / "agentstack.yaml", "")
    cfg = load_config(tmp_path, global_path=tmp_path / "absent.yaml")
    assert cfg == Config()


def test_non_mapping_file_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "agentstack.yaml", "- a\n- b\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path, global_path=tmp_path / "absent.yaml")


def test_invalid_yaml_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "agentstack.yaml", "gpu: [unclosed\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path, global_path=tmp_path / "absent.yaml")


def test_global_trust_matches_canonical_repo_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(repo, target_is_directory=True)
    global_cfg = _write(tmp_path / "global.yaml", f"trusted_repos: ['{repo}']\n")
    cfg = load_config(repo, global_path=global_cfg)
    assert cfg.is_repo_trusted(alias)
    assert not cfg.is_repo_trusted(repo / "child")


def test_repositories_cannot_grant_themselves_trust(tmp_path: Path) -> None:
    _write(tmp_path / "agentstack.yaml", f"trusted_repos: ['{tmp_path}']\n")
    with pytest.raises(ConfigError, match="only in the global"):
        load_config(tmp_path, global_path=tmp_path / "absent.yaml")


def test_overrides_cannot_grant_trust(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="only in the global"):
        load_config(overrides={"trusted_repos": [str(tmp_path)]}, global_path=tmp_path / "none")


def test_trusted_repo_paths_must_be_absolute() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        Config(trusted_repos=[Path("relative")])
