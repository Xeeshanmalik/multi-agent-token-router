import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentstack.contracts import (
    TELEMETRY_SCHEMA_VERSION,
    Adapter,
    AgentResult,
    Backend,
    ClassifierOutput,
    RouteHint,
    RoutingDecision,
    TaskSpec,
    TaskStatus,
    WorkerResult,
    telemetry_schema_sql,
    worker_result_json_schema,
)


def _agent_result(**overrides: object) -> AgentResult:
    data: dict[str, object] = {
        "ok": True,
        "summary": "Added a docstring.",
        "files_changed": ["a.py"],
        "followups": [],
        "session_id": "s1",
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": 0.01,
        "duration_s": 1.5,
        "raw_path": Path("runs/t1/1"),
    }
    data.update(overrides)
    return AgentResult.model_validate(data)


def test_agent_result_round_trips_json() -> None:
    result = _agent_result()
    assert AgentResult.model_validate_json(result.model_dump_json()) == result
    assert result.error_kind == "none"


def test_agent_result_rejects_unknown_error_kind() -> None:
    with pytest.raises(ValidationError):
        _agent_result(error_kind="oops")


def test_agent_result_rejects_long_summary() -> None:
    with pytest.raises(ValidationError):
        _agent_result(summary="word " * 151)


def test_worker_result_schema_is_strict() -> None:
    schema = worker_result_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "summary", "files_changed", "followups"}


def test_worker_result_rejects_extra_keys() -> None:
    with pytest.raises(ValidationError):
        WorkerResult.model_validate(
            {"status": "done", "summary": "ok", "files_changed": [], "followups": [], "x": 1}
        )


def test_classifier_output_bounds() -> None:
    base = {
        "task_type": "bugfix",
        "complexity": 2,
        "est_files_touched": 1,
        "needs_design": False,
        "context_tokens": 100,
        "risk": "low",
        "multimodal": False,
        "confidence": 0.9,
        "rationale": "single-file fix",
    }
    assert ClassifierOutput.model_validate(base).complexity == 2
    with pytest.raises(ValidationError):
        ClassifierOutput.model_validate({**base, "complexity": 6})


def test_route_hint_defaults() -> None:
    hint = RouteHint(allowed=["local", "codex"])
    assert hint.forced is None
    assert hint.readonly is False
    assert hint.reasons == []


def test_task_spec_is_frozen() -> None:
    spec = TaskSpec(id="t1", text="fix it")
    with pytest.raises(ValidationError):
        spec.text = "other"  # type: ignore[misc]


def test_task_status_values() -> None:
    assert TaskStatus("escalated") is TaskStatus.ESCALATED


def test_adapter_protocol_runtime_check() -> None:
    class Dummy:
        name = "dummy"
        tier = 0

        def available(self) -> bool:
            return True

        def run(self, task: TaskSpec, cwd: Path, readonly: bool, resume: str | None) -> AgentResult:
            return _agent_result()

    assert isinstance(Dummy(), Adapter)


def test_backend_protocol_runtime_check() -> None:
    class DummyBackend:
        name = "dummy"

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def health(self) -> bool:
            return True

        def endpoint(self) -> str:
            return "http://127.0.0.1:8000/v1"

        def model_id(self) -> str:
            return "m"

    assert isinstance(DummyBackend(), Backend)


def test_routing_decision_rejects_tier_above_three() -> None:
    with pytest.raises(ValidationError):
        RoutingDecision(
            task_id="t1",
            layer="classifier",
            agent="claude",
            tier=4,
            readonly=False,
            candidates=["claude"],
            reasons=[],
        )


def test_routing_decision_round_trips_json() -> None:
    decision = RoutingDecision(
        task_id="t1",
        layer="policy",
        agent="local",
        tier=0,
        readonly=True,
        candidates=["local", "codex"],
        reasons=["short question, no file reference"],
    )
    assert RoutingDecision.model_validate_json(decision.model_dump_json()) == decision


def _apply_schema() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(telemetry_schema_sql())
    return conn


def test_telemetry_schema_creates_tables() -> None:
    conn = _apply_schema()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {
        "tasks",
        "decisions",
        "attempts",
        "bandit",
        "budget_ledger",
        "budget_reservations",
        "context_measurements",
        "adaptive_outcomes",
        "adaptive_decisions",
        "evaluation_runs",
        "evaluation_cases",
    }


def test_telemetry_schema_version_matches_contract() -> None:
    conn = _apply_schema()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == TELEMETRY_SCHEMA_VERSION


def test_telemetry_schema_is_idempotent() -> None:
    conn = _apply_schema()
    conn.executescript(telemetry_schema_sql())


def test_telemetry_schema_enforces_checks() -> None:
    conn = _apply_schema()
    conn.execute(
        "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status) VALUES "
        "('t1', 'r', '2026-12-07T00:00:00Z', 'h', 'queued')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO attempts (task_id, n, agent, tier, readonly, duration_s, ok) "
            "VALUES ('t1', 1, 'claude', 7, 0, 1.0, 1)"
        )
