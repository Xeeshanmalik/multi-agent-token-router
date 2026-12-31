"""Evaluation CLI refuses missing consent/commands before any adapter execution."""

import re
from pathlib import Path

from typer.testing import CliRunner

from agentstack.cli import app
from agentstack.commands import evaluate

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def test_eval_requires_explicit_batch_consent_before_repository_or_runtime(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        evaluate,
        "repository_root",
        lambda root: (_ for _ in ()).throw(AssertionError("consent refusal inspected repository")),
    )
    result = CliRunner().invoke(app, ["eval"], env={"FORCE_COLOR": "1"})
    assert result.exit_code == 2
    assert "--yes" in ANSI.sub("", result.output)


def test_eval_help_preserves_existing_flags() -> None:
    result = CliRunner().invoke(app, ["eval", "--help"], env={"FORCE_COLOR": "1"})
    assert result.exit_code == 0
    assert "--golden" in ANSI.sub("", result.output)
    assert "--yes" in ANSI.sub("", result.output)
