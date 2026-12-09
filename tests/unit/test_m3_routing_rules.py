"""L1 deterministic rules through `Router.guard` (§5.5)."""

from pathlib import Path

from agentstack.config import Config
from agentstack.contracts import AgentName, RouteHint, RoutingContext, RunOptions, TaskSpec
from agentstack.director.policy import Router

ALL: list[AgentName] = ["local", "codex", "google", "claude"]


def _guard(
    repo: Path,
    text: str,
    *,
    eligible: list[AgentName] = ALL,
    options: RunOptions | None = None,
    **ctx: object,
) -> RouteHint:
    context = RoutingContext.model_validate({"repo_root": repo, **ctx})
    task = TaskSpec(id="t1", text=text)
    return Router(Config(), None).guard(task, context, options or RunOptions(), eligible)


def _secret_repo(tmp_path: Path) -> Path:
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "api.txt").write_text("x\n")
    return tmp_path


def test_privacy_beats_forced_cloud_tag(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    hint = _guard(repo, "Rotate secrets/api.txt", options=RunOptions(forced_agent="claude"))
    assert (hint.forced, hint.allowed) == (None, ["local"])


def test_privacy_rejection_of_forced_tag_is_explained(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    hint = _guard(repo, "Rotate secrets/api.txt", options=RunOptions(forced_agent="claude"))
    assert any("@claude not honored: privacy" in reason for reason in hint.reasons)


def test_privacy_lock_without_local_allows_nothing(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    hint = _guard(repo, "Rotate secrets/api.txt", eligible=["codex", "claude"])
    assert hint.allowed == []


def test_forced_tag_honored_when_eligible(tmp_path: Path) -> None:
    hint = _guard(tmp_path, "Add a CLI flag", options=RunOptions(forced_agent="codex"))
    assert hint.forced == "codex"


def test_forced_tag_dropped_when_excluded_by_budget(tmp_path: Path) -> None:
    options = RunOptions(forced_agent="claude")
    hint = _guard(tmp_path, "Add a CLI flag", eligible=["local", "codex"], options=options)
    assert hint.forced is None


def test_forced_tag_budget_rejection_is_explained(tmp_path: Path) -> None:
    options = RunOptions(forced_agent="claude")
    hint = _guard(tmp_path, "Add a CLI flag", eligible=["local", "codex"], options=options)
    assert "@claude not honored: unavailable or over budget" in hint.reasons


def test_excluded_agents_never_reappear(tmp_path: Path) -> None:
    hint = _guard(tmp_path, "Add a CLI flag", eligible=["claude", "local"])
    assert hint.allowed == ["local", "claude"]


def test_review_keyword_sets_readonly(tmp_path: Path) -> None:
    assert _guard(tmp_path, "Review the parser changes").readonly


def test_requested_readonly_is_sticky(tmp_path: Path) -> None:
    hint = _guard(tmp_path, "Add a CLI flag", options=RunOptions(readonly=True))
    assert hint.readonly


def test_plain_edit_is_not_readonly(tmp_path: Path) -> None:
    assert not _guard(tmp_path, "Add a CLI flag").readonly


def test_long_context_sets_readonly_for_google(tmp_path: Path) -> None:
    assert _guard(tmp_path, "Find where retries happen", context_tokens=200_000).readonly
