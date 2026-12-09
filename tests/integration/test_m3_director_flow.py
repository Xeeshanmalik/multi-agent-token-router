"""Director lifecycle over real Router, budget, state, worktrees, verifier and telemetry."""

import json
from pathlib import Path

import pytest
from fake_openai_server import FakeOpenAIServer
from test_m3_director_support import Env, fake, git, make_env, writes

from agentstack.adapters.fake import FakeAdapter, FakeOutcome
from agentstack.config import Config, Routing
from agentstack.contracts import AgentName, TaskStatus
from agentstack.llm.local_client import LocalClient

BUG = "fix the off-by-one bug in utils.py"


def ladder(tmp: Path, **scripts: list[FakeOutcome]) -> dict[tuple[AgentName, int], FakeAdapter]:
    spec: list[tuple[AgentName, int]] = [
        ("local", 0),
        ("local", 1),
        ("codex", 2),
        ("google", 2),
        ("claude", 3),
    ]
    answer = [FakeOutcome(summary="an answer")]
    return {
        (a, t): fake(tmp, a, t, *scripts.get(f"{a}{t}", answer if t == 0 else [writes()]))
        for a, t in spec
    }


def worktree(env: Env, task_id: str = "t1") -> Path:
    return env.repo / ".agentstack" / "worktrees" / task_id


def test_tier_zero_answers_locally_without_creating_a_worktree(tmp_path: Path) -> None:
    env = make_env(tmp_path, ladder(tmp_path))
    record = env.run("what does this function do?")
    assert record.status is TaskStatus.PASSED
    assert [a.role for a in record.attempts] == ["tier0"]
    assert not worktree(env).exists()
    assert env.rows("SELECT status FROM tasks WHERE id='t1'") == [("passed",)]


def test_forced_local_worker_passes_in_a_real_verified_worktree(tmp_path: Path) -> None:
    env = make_env(tmp_path, ladder(tmp_path))
    record = env.run(BUG, forced_agent="local")
    assert record.status is TaskStatus.PASSED
    assert (worktree(env) / "result.txt").read_text(encoding="utf-8") == "ok\n"
    assert record.workspace is not None
    assert record.attempts[0].verification is not None
    assert record.attempts[0].verification.passed is True
    assert not (env.repo / "result.txt").exists()  # nothing reaches the source checkout


def test_state_and_telemetry_agree_with_the_returned_record(tmp_path: Path) -> None:
    env = make_env(tmp_path, ladder(tmp_path))
    record = env.run(BUG, forced_agent="codex")
    assert env.store.get("t1") == record
    assert env.rows("SELECT status, final_agent FROM tasks WHERE id='t1'") == [("passed", "codex")]
    assert env.rows("SELECT n, role, agent, verify_passed FROM attempts") == [
        (1, "worker", "codex", 1)
    ]


def test_second_tier_success_reuses_the_worktree(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome(summary="did nothing")])
    env = make_env(tmp_path, adapters)
    record = env.run(BUG, forced_agent="local")
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 1
    assert [a.decision.agent for a in record.attempts] == ["local", "codex"]
    assert record.attempts[0].verification is not None
    assert record.attempts[0].verification.passed is False
    assert adapters[("local", 1)].calls[0].cwd == adapters[("codex", 2)].calls[0].cwd
    assert len(git(worktree(env), "worktree", "list").splitlines()) == 2  # source + one task
    assert (env.repo / ".agentstack" / "notes" / "t1.md").is_file()
    assert [tokens for _, tokens, _ in env.summaries] == [300]


def test_passed_task_is_mergeable_by_the_real_workspace_manager(tmp_path: Path) -> None:
    env = make_env(tmp_path, ladder(tmp_path))
    record = env.run(BUG, forced_agent="codex")
    assert record.workspace is not None
    env.workspaces.merge(record.workspace)
    assert (env.repo / "result.txt").read_text(encoding="utf-8") == "ok\n"


def test_rate_limit_falls_back_laterally_without_escalating(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome(kind="rate_limit")])
    env = make_env(tmp_path, adapters)
    record = env.run(BUG, forced_agent="codex")
    assert record.status is TaskStatus.PASSED
    assert record.escalations == 0
    assert [a.decision.agent for a in record.attempts] == ["codex", "google"]
    assert env.rows("SELECT agent, role FROM budget_reservations ORDER BY n") == [
        ("codex", "worker"),
        ("google", "worker"),
    ]


def test_escalations_stop_at_the_configured_maximum(tmp_path: Path) -> None:
    nothing = [FakeOutcome()]
    adapters = ladder(tmp_path, local1=nothing, codex2=nothing, claude3=nothing)
    config = Config(routing=Routing(max_escalations=1))
    env = make_env(tmp_path, adapters, config=config)
    record = env.run(BUG, forced_agent="local")
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("max_escalations")
    assert adapters[("claude", 3)].calls == []
    assert env.rows("SELECT status FROM tasks WHERE id='t1'") == [("failed",)]


def test_privacy_local_failure_makes_zero_cloud_calls(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, local1=[FakeOutcome()])
    env = make_env(tmp_path, adapters)
    record = env.run("read .env and fix the bug")
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("privacy_locked")
    assert all(not adapters[k].calls for k in adapters if k[0] != "local")
    assert {r[0] for r in env.rows("SELECT agent FROM budget_reservations")} == {"local"}


def test_an_over_budget_forced_agent_is_not_honored_and_no_cloud_call_is_made(
    tmp_path: Path,
) -> None:
    adapters = ladder(tmp_path)
    config = Config.model_validate(
        {"budgets": {"usd_per_day": {"claude": 0, "codex": 0, "google": 0}}}
    )
    env = make_env(tmp_path, adapters, config=config)
    record = env.run(BUG, forced_agent="codex")
    assert record.status is TaskStatus.PASSED
    assert record.attempts[0].decision.agent == "local"
    assert any("not honored" in r for r in record.attempts[0].decision.reasons)
    assert all(not adapters[k].calls for k in adapters if k[0] != "local")
    assert {r[0] for r in env.rows("SELECT agent FROM budget_reservations")} == {"local"}


def test_budget_exhaustion_with_no_local_route_stops_before_any_dispatch(tmp_path: Path) -> None:
    adapters = {k: v for k, v in ladder(tmp_path).items() if k[0] != "local"}
    config = Config.model_validate(
        {"budgets": {"usd_per_day": {"claude": 0, "codex": 0, "google": 0}}}
    )
    env = make_env(tmp_path, adapters, config=config)
    record = env.run(BUG, forced_agent="codex")
    assert record.status is TaskStatus.FAILED
    assert (record.stop_reason or "").startswith("budget_exhausted")
    assert all(not a.calls for a in adapters.values())
    assert env.store.get("t1").status is TaskStatus.FAILED
    assert env.rows("SELECT status FROM tasks WHERE id='t1'") == [("failed",)]
    assert env.rows("SELECT COUNT(*) FROM budget_reservations") == [(0,)]


def test_hourly_call_limit_carries_across_tasks(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    config = Config.model_validate(
        {"budgets": {"calls_per_hour": {"claude": 40, "codex": 1, "google": 60}}}
    )
    env = make_env(tmp_path, adapters, config=config)
    first = env.run(BUG, task_id="a", forced_agent="codex")
    second = env.run(BUG, task_id="b", forced_agent="codex")
    assert first.attempts[0].decision.agent == "codex"
    assert second.attempts[0].decision.agent == "google"  # same tier, other provider
    assert len(adapters[("codex", 2)].calls) == 1


def test_unknown_cloud_cost_is_retained_not_zeroed(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome(files={"result.txt": "ok\n"}, cost_usd=None)])
    env = make_env(tmp_path, adapters)
    record = env.run(BUG, forced_agent="codex")
    assert record.has_unknown_cost is True
    assert env.rows("SELECT status, started FROM budget_reservations") == [("unknown", 1)]
    assert env.rows("SELECT cost_unknown FROM tasks WHERE id='t1'") == [(1,)]


def test_known_cost_is_settled_against_the_reservation(tmp_path: Path) -> None:
    outcome = FakeOutcome(files={"result.txt": "ok\n"}, cost_usd=0.2)
    env = make_env(tmp_path, ladder(tmp_path, codex2=[outcome]))
    record = env.run(BUG, forced_agent="codex")
    assert record.known_cost_usd == pytest.approx(0.2)
    assert env.rows("SELECT status, actual_usd FROM budget_reservations") == [("settled", 0.2)]


def test_category_floor_starts_a_failing_category_one_tier_higher(tmp_path: Path) -> None:
    adapters = ladder(tmp_path, codex2=[FakeOutcome()])
    env = make_env(tmp_path, adapters)
    first = env.run(BUG, task_id="seed")
    assert [a.decision.agent for a in first.attempts] == ["codex", "claude"]
    second = env.run(BUG, task_id="after")
    assert second.attempts[0].decision.agent == "claude"
    assert any("category floor" in r for r in (second.decision.reasons if second.decision else []))
    assert len(adapters[("codex", 2)].calls) == 1


def test_complexity_five_stops_for_fanout_with_no_dispatch_or_worktree(tmp_path: Path) -> None:
    reply = {
        "task_type": "feature",
        "complexity": 5,
        "est_files_touched": 20,
        "needs_design": True,
        "context_tokens": 5000,
        "risk": "medium",
        "multimodal": False,
        "confidence": 0.9,
        "rationale": "epic",
    }
    adapters = ladder(tmp_path)
    with FakeOpenAIServer(json_reply=json.dumps(reply)) as server:
        client = LocalClient(
            server.endpoint,
            server.model,
            lambda effort: {"reasoning_effort": effort},
            retries=0,
            sleep=lambda _s: None,
        )
        env = make_env(tmp_path, adapters, client=client)
        record = env.run("build the whole billing platform across the repo")
    assert record.stop_reason == "fanout_requires_m7"
    assert all(not a.calls for a in adapters.values())
    assert not (env.repo / ".agentstack" / "worktrees").exists()
    assert env.rows("SELECT COUNT(*) FROM budget_reservations") == [(0,)]
    assert env.rows("SELECT status FROM tasks WHERE id='t1'") == [("failed",)]


def test_dry_run_leaves_no_trace_on_disk(tmp_path: Path) -> None:
    adapters = ladder(tmp_path)
    env = make_env(tmp_path, adapters)
    record = env.run(BUG, dry_run=True)
    assert record.decision is not None
    assert not (env.repo / ".agentstack").exists()
    assert not env.db.exists()
    assert all(not a.calls for a in adapters.values())
    assert env.confirmations == []


def test_plan_matches_the_decision_run_would_make(tmp_path: Path) -> None:
    env = make_env(tmp_path, ladder(tmp_path))
    from agentstack.contracts import RoutingContext

    planned = env.director.plan(env.task(BUG), RoutingContext(repo_root=env.repo), env.options())
    record = env.run(BUG)
    assert (planned.agent, planned.tier) == (
        record.attempts[0].decision.agent,
        record.attempts[0].decision.tier,
    )


def test_cancellation_is_persisted_in_state_and_telemetry(tmp_path: Path) -> None:
    class Cancelled(FakeAdapter):
        def run(self, task, cwd, readonly, resume):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt

    adapters = ladder(tmp_path)
    adapters[("codex", 2)] = Cancelled(name="codex", tier=2, runs_dir=tmp_path / "runs")
    env = make_env(tmp_path, adapters)
    with pytest.raises(KeyboardInterrupt):
        env.run(BUG, forced_agent="codex")
    record = env.store.get("t1")
    assert (record.stop_reason or "").startswith("cancelled")
    assert env.rows("SELECT status FROM tasks WHERE id='t1'") == [("failed",)]
    assert env.rows("SELECT status, started FROM budget_reservations") == [("unknown", 1)]
    assert adapters[("claude", 3)].calls == []


def test_deadline_blocks_a_further_reservation(tmp_path: Path) -> None:
    class Slow(FakeAdapter):
        clock = None

        def run(self, task, cwd, readonly, resume):  # type: ignore[no-untyped-def]
            self.clock.offset += 1000
            return super().run(task, cwd, readonly, resume)

    slow = Slow(name="codex", tier=2, script=[FakeOutcome()], runs_dir=tmp_path / "runs")
    adapters = ladder(tmp_path)
    adapters[("codex", 2)] = slow
    env = make_env(tmp_path, adapters)
    slow.clock = env.clock  # type: ignore[assignment]
    record = env.director.run(
        env.task(BUG, timeout_s=100),
        __import__("agentstack.contracts", fromlist=["RoutingContext"]).RoutingContext(
            repo_root=env.repo
        ),
        env.options(forced_agent="codex"),
    )
    assert (record.stop_reason or "").startswith("deadline_exceeded")
    assert env.rows("SELECT COUNT(*) FROM budget_reservations") == [(1,)]
    assert adapters[("claude", 3)].calls == []
