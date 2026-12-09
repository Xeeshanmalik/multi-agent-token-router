"""`Router.route` end to end with a stub local client (§5.5-5.6, M3)."""

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel

from agentstack.config import Config
from agentstack.contracts import (
    AgentName,
    CategorySample,
    ClassifierOutput,
    RouteUnavailableError,
    RoutingContext,
    RoutingDecision,
    RoutingService,
    RunOptions,
    TaskSpec,
)
from agentstack.director.policy import Router
from agentstack.llm.local_client import LocalClient, LocalClientError

ALL: list[AgentName] = ["local", "codex", "google", "claude"]


class StubClient:
    """Records each `chat_json` call; returns a scripted output or raises."""

    def __init__(self, error: Exception | None = None, **over: object) -> None:
        self.error = error
        self.over = over
        self.calls: list[dict[str, Any]] = []

    def chat_json(
        self,
        messages: list[dict[str, str]],
        model_cls: type[BaseModel],
        *,
        effort: str,
        cancel: object = None,
        deadline: float | None = None,
    ) -> Any:
        self.calls.append({"effort": effort, "deadline": deadline})
        if self.error is not None:
            raise self.error
        base = {
            "task_type": "feature",
            "complexity": 3,
            "est_files_touched": 2,
            "needs_design": False,
            "context_tokens": 1000,
            "risk": "low",
            "multimodal": False,
            "confidence": 0.9,
            "rationale": "r",
        }
        return ClassifierOutput.model_validate({**base, **self.over})


def _route(
    repo: Path,
    text: str,
    client: StubClient | None = None,
    *,
    eligible: list[AgentName] = ALL,
    options: RunOptions | None = None,
    history: list[CategorySample] | None = None,
    **ctx: object,
) -> RoutingDecision:
    router = Router(Config(), cast(LocalClient, client))
    context = RoutingContext.model_validate({"repo_root": repo, **ctx})
    task = TaskSpec(id="t1", text=text)
    return router.route(task, context, options or RunOptions(), eligible, history or [])


def _secret_repo(tmp_path: Path) -> Path:
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "db.txt").write_text("x\n")
    return tmp_path


def test_router_satisfies_routing_service() -> None:
    assert isinstance(Router(Config(), None), RoutingService)


def test_short_question_routes_to_tier0_local(tmp_path: Path) -> None:
    decision = _route(tmp_path, "What does the retry loop do?", StubClient())
    assert (decision.agent, decision.tier, decision.layer) == ("local", 0, "policy")


def test_short_question_skips_classifier(tmp_path: Path) -> None:
    stub = StubClient()
    _route(tmp_path, "What does the retry loop do?", stub)
    assert stub.calls == []


def test_question_with_file_reference_is_classified(tmp_path: Path) -> None:
    stub = StubClient()
    _route(tmp_path, "Why does src/retry.py loop forever?", stub)
    assert len(stub.calls) == 1


def test_classifier_call_uses_effort_off(tmp_path: Path) -> None:
    stub = StubClient()
    _route(tmp_path, "Add a --verbose flag", stub)
    assert stub.calls[0]["effort"] == "off"


def test_context_deadline_bounds_classifier(tmp_path: Path) -> None:
    stub = StubClient()
    deadline = time.monotonic() + 5
    _route(tmp_path, "Add a --verbose flag", stub, deadline=deadline)
    assert stub.calls[0]["deadline"] == deadline


def test_complexity_three_routes_to_codex(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Add a --verbose flag", StubClient())
    assert (decision.agent, decision.tier, decision.layer) == ("codex", 2, "classifier")


def test_budget_exclusion_survives_forced_tag(tmp_path: Path) -> None:
    options = RunOptions(forced_agent="codex")
    decision = _route(
        tmp_path,
        "Add a --verbose flag",
        StubClient(),
        eligible=["local", "claude"],
        options=options,
    )
    assert decision.agent != "codex"


def test_exclusion_survives_classifier_output(tmp_path: Path) -> None:
    stub = StubClient(complexity=4)
    decision = _route(tmp_path, "Add a --verbose flag", stub, eligible=["local", "codex"])
    assert decision.agent == "codex"


def test_exclusion_survives_heuristic_fallback(tmp_path: Path) -> None:
    stub = StubClient(error=LocalClientError("down"))
    text = "Redesign the plugin architecture"
    decision = _route(tmp_path, text, stub, eligible=["local", "codex"])
    assert (decision.agent, decision.layer) == ("codex", "heuristic")


def test_heuristic_route_is_labelled(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Add a --verbose flag", None)
    assert any(r.startswith("classifier=heuristic") for r in decision.reasons)


def test_privacy_lock_keeps_complex_task_local(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    decision = _route(repo, "Rework secrets/db.txt loading", StubClient(complexity=4))
    assert (decision.agent, decision.tier) == ("local", 1)


def test_privacy_lock_beats_forced_tag_in_route(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    options = RunOptions(forced_agent="claude")
    decision = _route(repo, "Rework secrets/db.txt loading", StubClient(), options=options)
    assert decision.candidates == ["local"]


def test_privacy_lock_without_local_raises(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    with pytest.raises(RouteUnavailableError):
        _route(repo, "Rework secrets/db.txt", StubClient(), eligible=["codex", "claude"])


def test_privacy_lock_without_local_never_classifies(tmp_path: Path) -> None:
    repo = _secret_repo(tmp_path)
    stub = StubClient()
    with pytest.raises(RouteUnavailableError):
        _route(repo, "Rework secrets/db.txt", stub, eligible=["codex"])
    assert stub.calls == []


def test_no_eligible_agent_raises(tmp_path: Path) -> None:
    with pytest.raises(RouteUnavailableError):
        _route(tmp_path, "Add a --verbose flag", StubClient(), eligible=[])


def test_forced_tag_is_honored_with_forced_layer(tmp_path: Path) -> None:
    options = RunOptions(forced_agent="claude")
    decision = _route(tmp_path, "Add a --verbose flag", StubClient(), options=options)
    assert (decision.agent, decision.layer) == ("claude", "forced")


def test_long_context_prefers_google_readonly(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Find all retry call sites", StubClient(), context_tokens=200_000)
    assert (decision.agent, decision.readonly) == ("google", True)


def test_multimodal_prefers_google(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Match this mockup", StubClient(), multimodal=True)
    assert decision.agent == "google"


def test_repo_audit_prefers_google_readonly(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Audit the repo for dead code", StubClient())
    assert (decision.agent, decision.readonly) == ("google", True)


def test_review_task_is_readonly(tmp_path: Path) -> None:
    assert _route(tmp_path, "Review the parser module changes", StubClient()).readonly


def test_complexity_five_indicates_fanout(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Build the plugin system", StubClient(complexity=5))
    assert decision.fanout


def test_fanout_reason_names_m7(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Build the plugin system", StubClient(complexity=5))
    assert any("M7" in reason for reason in decision.reasons)


def test_category_floor_bumps_route(tmp_path: Path) -> None:
    created = datetime(2026, 12, 1, tzinfo=UTC)
    history = [
        CategorySample(
            task_id=f"f{i}", task_type="feature", tier=2, passed=False, created_at=created
        )
        for i in range(3)
    ]
    decision = _route(tmp_path, "Add a --verbose flag", StubClient(), history=history)
    assert (decision.agent, decision.tier) == ("claude", 3)


def test_sensitive_code_bumps_route(tmp_path: Path) -> None:
    decision = _route(tmp_path, "Add an auth header option", StubClient())
    assert decision.tier == 3
