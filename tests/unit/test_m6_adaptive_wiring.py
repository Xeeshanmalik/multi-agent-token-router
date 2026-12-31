"""Coordinator lifecycle preserves shadow authority and missing verification evidence."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_m3_orchestration_support import decision_for, fake

from agentstack.config import Config
from agentstack.contracts import AttemptRecord, BanditCell, TaskRecord, TaskSpec, TaskStatus
from agentstack.director.adaptive_runtime import AdaptiveLifecycle
from agentstack.director.meta_router import MetaRouter


class Cells:
    def __init__(self) -> None:
        self.outcomes = []

    def cells(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return [
            BanditCell(
                task_type="bugfix",
                complexity=3,
                agent=agent,
                evidence="fake",
                successes=4,
                known_cost_samples=4,
                known_cost_total_usd=cost,
            )
            for agent, cost in [("codex", 4.0), ("google", 0.4)]
        ]

    def record(self, outcome):  # type: ignore[no-untyped-def]
        self.outcomes.append(outcome)


def test_shadow_keeps_baseline_and_active_mode_uses_guarded_proposal() -> None:
    config = Config()
    config.routing.meta_router.min_samples = 1
    config.routing.meta_router.success_threshold = 0.5
    config.routing.meta_router.explore_rate = 0
    baseline = decision_for("codex", 2)
    baseline.candidates = ["codex", "google"]
    baseline.classifier = baseline.classifier.model_copy(
        update={"task_type": "bugfix", "complexity": 3}
    )
    cells = Cells()
    for shadow in (True, False):
        config.routing.meta_router.shadow = shadow
        service = AdaptiveLifecycle(
            config,
            MetaRouter(config.routing.meta_router, random_value=lambda: 1),
            cells,
            object(),
            evidence="fake",
        )
        decision, observed = service.choose(
            baseline,
            [("codex", 2), ("google", 2)],
            ["codex", "google"],
            1.0,
            created_at=datetime.now(UTC),
            duration_s=0.1,
        )
        assert decision.agent == ("codex" if shadow else "google")
        assert decision.shadow_choice == "google"
        assert observed.applied is (not shadow)


def test_missing_worker_verification_is_unknown_not_a_learned_failure(tmp_path: Path) -> None:
    config, cells = Config(), Cells()
    service = AdaptiveLifecycle(
        config,
        MetaRouter(config.routing.meta_router, random_value=lambda: 1),
        cells,
        object(),
        evidence="fake",
    )
    now = datetime.now(UTC)
    decision = decision_for("codex", 2)
    result = fake(tmp_path, "codex", 2).run(TaskSpec(id="t1", text="fix"), tmp_path, True, None)
    record = TaskRecord(
        id="t1",
        repo_root=tmp_path,
        created_at=now,
        updated_at=now,
        text_hash="hash",
        max_usd=1.0,
        status=TaskStatus.PASSED,
        decision=decision,
        attempts=[
            AttemptRecord(
                task_id="t1", n=1, role="worker", decision=decision, result=result, created_at=now
            )
        ],
    )
    service.finish(record)
    assert cells.outcomes[0].success is None


def test_adaptive_work_cannot_extend_the_plan_deadline(tmp_path: Path) -> None:
    from test_m3_orchestration_support import build

    from agentstack.contracts import AdaptiveObservation
    from agentstack.director.orchestrator import NoEligibleRouteError

    adapter = fake(tmp_path, "codex", 2)
    harness = build(tmp_path, {("codex", 2): adapter}, decision_for("codex", 2))

    class Slow:
        def choose(self, baseline, *args, **kwargs):  # type: ignore[no-untyped-def]
            harness.clock.t += 2
            return baseline, AdaptiveObservation(
                task_id="t1",
                created_at=harness.clock.now(),
                evidence="fake",
                baseline_agent="codex",
                baseline_tier=2,
                proposed_agent="codex",
                proposed_tier=2,
                eligible=False,
                shadow=True,
                applied=False,
                explored=False,
                routing_duration_s=2.0,
            )

    harness.director._adaptive = Slow()
    with pytest.raises(NoEligibleRouteError, match="deadline_exceeded"):
        harness.director.plan(harness.task(), harness.context(deadline=1001), harness.options())
    assert harness.tasks.puts == []
    assert harness.budget.tickets == []
    assert adapter.calls == []
