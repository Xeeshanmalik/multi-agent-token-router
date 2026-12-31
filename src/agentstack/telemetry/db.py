"""`SqliteTelemetryStore`: text-free task, decision and attempt telemetry (§5.13).

Uses the coordinator-owned schema v2 and `migrate_telemetry`; it never applies DDL itself.
Raw prompts and transcripts are never stored. The original task text is written only to the
designated `tasks.task_text` column, and only when `store_text=True`.
"""

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from agentstack.contracts import (
    AttemptRecord,
    CategorySample,
    RoutingDecision,
    TaskRecord,
    TaskSpec,
)
from agentstack.telemetry.db_conn import Database
from agentstack.telemetry.db_history import category_history


def _require_task(conn: sqlite3.Connection, task_id: str) -> None:
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
        raise KeyError(task_id)


class SqliteTelemetryStore:
    """Satisfies `contracts.TelemetryStore`. Constructing it creates no files."""

    def __init__(
        self, db_path: Path, *, store_text: bool = False, evaluation_run_id: str | None = None
    ) -> None:
        self._db = Database(db_path)
        self._store_text = store_text
        self._evaluation_run_id = evaluation_run_id

    def begin(self, task: TaskSpec, record: TaskRecord) -> None:
        """Insert or refresh the task row (idempotent); keeps the first-seen text hash."""
        if task.id != record.id:
            raise ValueError("task and record ids differ")
        repo_hash = hashlib.sha256(str(record.repo_root).encode()).hexdigest()[:16]
        text = task.text if self._store_text else None
        with self._db.transaction() as conn:
            previous = conn.execute(
                "SELECT evaluation_run_id FROM tasks WHERE id=?", (task.id,)
            ).fetchone()
            if previous is not None and previous[0] != self._evaluation_run_id:
                raise ValueError("task evaluation identity cannot change")
            conn.execute(
                "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status, max_usd,"
                " task_text,evaluation_run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET status = excluded.status,"
                " max_usd = MIN(COALESCE(tasks.max_usd, excluded.max_usd), excluded.max_usd),"
                " task_text = COALESCE(excluded.task_text, tasks.task_text)",
                (
                    record.id,
                    repo_hash,
                    record.created_at.isoformat(),
                    record.text_hash,
                    record.status.value,
                    record.max_usd,
                    text,
                    self._evaluation_run_id,
                ),
            )

    def record_decision(self, decision: RoutingDecision) -> None:
        """Record a routing decision once (identical repeats are ignored) and its category."""
        row = (
            decision.task_id,
            decision.layer,
            decision.agent,
            json.dumps(decision.candidates),
            json.dumps(decision.reasons),
            decision.shadow_choice,
        )
        with self._db.transaction() as conn:
            _require_task(conn, decision.task_id)
            seen = conn.execute(
                "SELECT 1 FROM decisions WHERE task_id = ? AND layer = ? AND choice = ?"
                " AND candidates_json = ? AND reasons_json = ? AND shadow_choice IS ?",
                row,
            ).fetchone()
            if seen is None:
                conn.execute(
                    "INSERT INTO decisions (task_id, layer, choice, candidates_json,"
                    " reasons_json, shadow_choice) VALUES (?, ?, ?, ?, ?, ?)",
                    row,
                )
            if decision.classifier is not None:
                conn.execute(
                    "UPDATE tasks SET task_type = ?, complexity = ?, risk = ? WHERE id = ?",
                    (
                        decision.classifier.task_type,
                        decision.classifier.complexity,
                        decision.classifier.risk,
                        decision.task_id,
                    ),
                )

    def record_attempt(self, attempt: AttemptRecord) -> None:
        """Insert or update one attempt, including its verification and review outcome."""
        result, decision = attempt.result, attempt.decision
        verify = attempt.verification
        with self._db.transaction() as conn:
            _require_task(conn, attempt.task_id)
            conn.execute(
                "INSERT INTO attempts (task_id, n, agent, tier, readonly, tokens_in, tokens_out,"
                " cost_usd, duration_s, ok, verify_passed, review_passed, error_kind, role,"
                " worker_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(task_id, n) DO UPDATE SET agent = excluded.agent,"
                " tier = excluded.tier, readonly = excluded.readonly,"
                " tokens_in = excluded.tokens_in, tokens_out = excluded.tokens_out,"
                " cost_usd = excluded.cost_usd, duration_s = excluded.duration_s,"
                " ok = excluded.ok, verify_passed = excluded.verify_passed,"
                " review_passed = excluded.review_passed, error_kind = excluded.error_kind,"
                " role = excluded.role, worker_status = excluded.worker_status",
                (
                    attempt.task_id,
                    attempt.n,
                    decision.agent,
                    decision.tier,
                    int(decision.readonly),
                    result.tokens_in,
                    result.tokens_out,
                    result.cost_usd,
                    result.duration_s,
                    int(result.ok),
                    None if verify is None else int(verify.passed),
                    None if attempt.review_passed is None else int(attempt.review_passed),
                    result.error_kind,
                    attempt.role,
                    result.worker_status,
                ),
            )

    def finish(self, record: TaskRecord) -> None:
        """Write terminal metadata: status, known cost, unknown-cost flag, tokens, duration."""
        tokens = sum(
            (a.result.tokens_in or 0) + (a.result.tokens_out or 0) for a in record.attempts
        )
        starters = [a for a in record.attempts if a.role != "review"]
        final = starters[-1].decision.agent if starters else None
        duration = max((record.updated_at - record.created_at).total_seconds(), 0.0)
        classifier = record.decision.classifier if record.decision else None
        with self._db.transaction() as conn:
            _require_task(conn, record.id)
            conn.execute(
                "UPDATE tasks SET status = ?, final_agent = ?, total_cost_usd = ?,"
                " total_tokens = ?, escalations = ?, duration_s = ?, cost_unknown = ?,"
                " task_type = COALESCE(?, task_type), complexity = COALESCE(?, complexity),"
                " risk = COALESCE(?, risk) WHERE id = ?",
                (
                    record.status.value,
                    final,
                    record.known_cost_usd,
                    tokens,
                    record.escalations,
                    duration,
                    int(record.has_unknown_cost),
                    classifier.task_type if classifier else None,
                    classifier.complexity if classifier else None,
                    classifier.risk if classifier else None,
                    record.id,
                ),
            )

    def category_history(self, task_type: str | None, window: int) -> Sequence[CategorySample]:
        """Read starting-tier outcomes without creating or migrating the database."""
        with self._db.read() as conn:
            return category_history(conn, task_type, window)
