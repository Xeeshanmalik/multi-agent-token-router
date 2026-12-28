"""Coordinator checks for honest M6 observations and additive schema preservation."""

import sqlite3
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentstack.contracts import (
    TELEMETRY_SCHEMA_VERSION,
    AdaptiveObservation,
    BanditCell,
    GoldenCase,
    GoldenExecutionResult,
    GoldenSet,
    telemetry_schema_sql,
)
from agentstack.telemetry.migrations import migrate_telemetry


def test_bandit_prior_is_not_an_observed_sample() -> None:
    cell = BanditCell(task_type="bugfix", complexity=3, agent="codex")
    assert cell.samples == 0
    assert (cell.alpha, cell.beta) == (1, 1)
    assert cell.mean_cost_usd is None


def test_bandit_unknown_cost_cannot_become_a_zero_sample() -> None:
    with pytest.raises(ValidationError):
        BanditCell(task_type="bugfix", complexity=3, agent="codex", successes=1)


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), -1.0, True])
def test_bandit_cost_requires_finite_nonnegative_money(cost: object) -> None:
    with pytest.raises(ValidationError):
        BanditCell.model_validate(
            dict(
                task_type="bugfix",
                complexity=3,
                agent="codex",
                successes=1,
                known_cost_samples=1,
                known_cost_total_usd=cost,
            )
        )


def test_shadow_observation_cannot_claim_dispatch() -> None:
    with pytest.raises(ValidationError):
        AdaptiveObservation(
            task_id="t",
            created_at=datetime.now(UTC),
            evidence="fake",
            baseline_agent="codex",
            baseline_tier=2,
            proposed_agent="claude",
            proposed_tier=3,
            eligible=True,
            shadow=True,
            applied=True,
            explored=False,
            routing_duration_s=0.1,
        )


def test_undispatched_case_cannot_claim_verified_success() -> None:
    with pytest.raises(ValidationError):
        GoldenExecutionResult(status="passed", executed=False, verified_pass=True)


def test_golden_set_rejects_duplicate_ids_and_boolean_version() -> None:
    case = GoldenCase(id="case", task="fix", repo_ref="a" * 40, verify="true", cheapest_tier=1)
    with pytest.raises(ValidationError):
        GoldenSet(cases=(case, case), manifest_digest="b" * 64)
    with pytest.raises(ValidationError):
        GoldenSet.model_validate(dict(version=True, cases=[case], manifest_digest="b" * 64))


def test_v3_migration_preserves_legacy_bandit_and_task_records() -> None:
    conn = sqlite3.connect(":memory:")
    old = telemetry_schema_sql().split("-- M6 provenance-aware")[0]
    conn.executescript(old.replace("PRAGMA user_version = 4;", "PRAGMA user_version = 3;"))
    conn.execute(
        "INSERT INTO tasks (id,repo_hash,created_at,text_hash,status) "
        "VALUES ('old','repo','2026-12-01T00:00:00Z','hash','passed')"
    )
    conn.execute("INSERT INTO bandit VALUES ('bugfix',3,'codex',8,2,0.3)")
    conn.commit()
    migrate_telemetry(conn)
    migrate_telemetry(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == TELEMETRY_SCHEMA_VERSION == 4
    assert conn.execute("SELECT alpha,beta,mean_cost FROM bandit").fetchone() == (8, 2, 0.3)
    assert conn.execute("SELECT id,status FROM tasks").fetchone() == ("old", "passed")
    assert conn.execute("SELECT COUNT(*) FROM adaptive_outcomes").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM adaptive_decisions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM evaluation_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM evaluation_cases").fetchone()[0] == 0
