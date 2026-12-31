"""`BudgetGuard`: persistent, race-free admission for cloud agents (§5.2 budgets, §5.10).

`preview` is advisory and read-only. `reserve` rechecks everything inside BEGIN IMMEDIATE and
inserts the reservation in the same transaction, so independent clients cannot both spend the
same headroom. `settle` is idempotent. Local inference costs zero and never touches cloud
quotas. Unknown estimates, unknown costs and unreconciled legacy usage fail closed.
"""

import math
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

from agentstack.config import Budgets
from agentstack.contracts import (
    AGENT_NAMES,
    AgentName,
    AgentResult,
    AttemptRole,
    BudgetDeniedError,
    BudgetSnapshot,
    BudgetTicket,
)
from agentstack.director.budget_usage import UnsafeStoreError, Usage, check_store, read_usage
from agentstack.telemetry.db_conn import Database

_EPS = 1e-9
_CLOUD: tuple[AgentName, ...] = ("codex", "google", "claude")


def _valid(estimate: float | None) -> bool:
    return estimate is not None and math.isfinite(estimate) and estimate >= 0


class BudgetGuard:
    """Satisfies `contracts.BudgetService`. Construction creates no files."""

    def __init__(self, db_path: Path, config: Budgets, *, now: Callable[[], datetime]) -> None:
        self._db = Database(db_path)
        self._config = config
        self._clock = now

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            raise ValueError("BudgetGuard needs a timezone-aware clock")
        return moment

    def _cap(self, task_cap_usd: float, usage: Usage | None) -> float:
        """Effective task cap: the minimum of config, the caller's cap and the persisted cap."""
        caps = [self._config.per_task_usd_max, task_cap_usd]
        if usage is not None and usage.task_cap_usd is not None:
            caps.append(usage.task_cap_usd)
        return max(min(caps), 0.0) if all(math.isfinite(c) for c in caps) else 0.0

    def _verdict(
        self,
        agent: AgentName,
        estimate: float | None,
        cap: float,
        usage: Usage | None,
        now: datetime,
    ) -> str | None:
        """Return why `agent` cannot be admitted, or None if it can."""
        if agent == "local":
            return None
        if estimate is None or not _valid(estimate):
            return f"{agent}: cost estimate is unknown or invalid"
        if cap <= 0:
            return "task cap is zero: no paid dispatch"
        used = 0.0 if usage is None else usage.task_used_usd
        if usage is not None and usage.task_overrun:
            return "task exceeded a reservation; reconcile before more paid calls"
        if used + estimate > cap + _EPS:
            return (
                f"task cap {cap:.2f} USD would be exceeded "
                f"(used {used:.2f}, estimate {estimate:.2f})"
            )
        if usage is None:
            return None
        if usage.legacy_unknown:
            return f"{agent}: unreconciled unknown-cost usage today; reconcile before cloud use"
        limit = getattr(self._config.usd_per_day, agent)
        if usage.day_usd + estimate > limit + _EPS:
            return (
                f"{agent}: daily limit {limit:.2f} USD would be exceeded (held {usage.day_usd:.2f})"
            )
        calls = getattr(self._config.calls_per_hour, agent)
        if usage.hour_calls + 1 > calls:
            return f"{agent}: hourly call limit {calls:g} reached"
        return None

    # -- preview --------------------------------------------------------------------------

    def preview(
        self, task_id: str, estimates: Mapping[AgentName, float | None], task_cap_usd: float
    ) -> BudgetSnapshot:
        """Return which agents could be admitted now; never creates, migrates or charges."""
        now = self._now()
        closed: str | None = None
        usage_by_agent: dict[AgentName, Usage | None] = {}
        try:
            with self._db.read() as conn:
                if conn is not None and check_store(conn):
                    # Task totals do not depend on the provider, so a local-only preview
                    # still reads them through one cloud provider's usage.
                    probes: list[AgentName] = [a for a in estimates if a != "local"] or ["claude"]
                    for agent in probes:
                        usage_by_agent[agent] = read_usage(conn, task_id, agent, now)
        except (UnsafeStoreError, sqlite3.Error) as exc:
            closed = f"budget store unavailable: {exc}"
        any_usage = next((u for u in usage_by_agent.values() if u is not None), None)
        cap = self._cap(task_cap_usd, any_usage)
        allowed: list[AgentName] = []
        reasons: dict[AgentName, str] = {}
        for agent in AGENT_NAMES:
            if agent not in estimates:
                continue
            why = closed if closed and agent != "local" else None
            why = why or self._verdict(agent, estimates[agent], cap, usage_by_agent.get(agent), now)
            if why is None:
                allowed.append(agent)
            else:
                reasons[agent] = why
        used = 0.0 if any_usage is None else any_usage.task_used_usd
        remaining = 0.0 if closed else max(cap - used, 0.0)
        return BudgetSnapshot(allowed=allowed, reasons=reasons, task_remaining_usd=remaining)

    # -- reserve --------------------------------------------------------------------------

    def headroom(
        self, task_id: str, agents: Sequence[AgentName], task_cap_usd: float
    ) -> float | None:
        """Conservative task/daily/hourly fraction for exploration; never grants admission."""
        now = self._now()
        fractions: list[float] = []
        try:
            with self._db.read() as conn:
                if conn is not None:
                    check_store(conn)
                probes: list[AgentName] = [a for a in agents if a != "local"] or ["claude"]
                for agent in probes:
                    if (
                        conn is not None
                        and conn.execute(
                            "SELECT 1 FROM budget_reservations WHERE status='unknown' AND "
                            "(task_id=? OR (day=? AND agent=?)) LIMIT 1",
                            (task_id, now.date().isoformat(), agent),
                        ).fetchone()
                        is not None
                    ):
                        return None
                    usage = read_usage(conn, task_id, agent, now) if conn is not None else None
                    if usage is not None and (usage.legacy_unknown or usage.task_overrun):
                        return None
                    cap = self._cap(task_cap_usd, usage)
                    if cap <= 0:
                        return None
                    used = usage.task_used_usd if usage is not None else 0.0
                    fractions.append(max(0.0, 1.0 - used / cap))
                    if agent in agents:
                        day_cap = getattr(self._config.usd_per_day, agent)
                        hour_cap = getattr(self._config.calls_per_hour, agent)
                        if day_cap <= 0 or hour_cap <= 0:
                            return 0.0
                        day = usage.day_usd if usage is not None else 0.0
                        hour = usage.hour_calls if usage is not None else 0
                        fractions.extend(
                            (max(0.0, 1.0 - day / day_cap), max(0.0, 1.0 - hour / hour_cap))
                        )
        except (UnsafeStoreError, sqlite3.Error):
            return None
        return min(fractions) if fractions else None

    def reserve(
        self,
        task_id: str,
        n: int,
        agent: AgentName,
        estimate_usd: float,
        task_cap_usd: float,
        *,
        role: AttemptRole = "worker",
    ) -> BudgetTicket:
        """Atomically admit and reserve one attempt, or raise BudgetDeniedError."""
        if agent != "local" and not _valid(estimate_usd):
            raise BudgetDeniedError(f"{agent}: cost estimate is unknown or invalid")
        now = self._now()
        reserved = 0.0 if agent == "local" else float(estimate_usd)
        ticket_id = uuid.uuid4().hex
        try:
            with self._db.transaction() as conn:
                if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
                    raise BudgetDeniedError("task is not registered in telemetry")
                usage = read_usage(conn, task_id, agent, now) if agent != "local" else None
                why = self._verdict(agent, reserved, self._cap(task_cap_usd, usage), usage, now)
                if why is not None:
                    raise BudgetDeniedError(why)
                conn.execute(
                    "INSERT INTO budget_reservations (id, task_id, n, agent, role, day, hour,"
                    " reserved_usd, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ticket_id,
                        task_id,
                        n,
                        agent,
                        role,
                        now.date().isoformat(),
                        now.hour,
                        reserved,
                        now.isoformat(),
                    ),
                )
        except sqlite3.IntegrityError:
            raise BudgetDeniedError(f"attempt {n} of task {task_id} is already reserved") from None
        except sqlite3.OperationalError as exc:
            raise BudgetDeniedError(f"budget database unavailable: {exc}") from None
        return BudgetTicket(
            id=ticket_id,
            task_id=task_id,
            n=n,
            agent=agent,
            role=role,
            day=now.date(),
            hour=now.hour,
            reserved_usd=reserved,
        )

    # -- settle ---------------------------------------------------------------------------

    def settle(self, ticket: BudgetTicket, result: AgentResult | None, *, started: bool) -> None:
        """Settle a ticket once. Repeat calls are no-ops; unknown started cost keeps liability."""
        now = self._now().isoformat()
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT status, task_id, n, agent, role, day, hour, reserved_usd"
                " FROM budget_reservations WHERE id = ?",
                (ticket.id,),
            ).fetchone()
            expected = (
                ticket.task_id,
                ticket.n,
                ticket.agent,
                ticket.role,
                ticket.day.isoformat(),
                ticket.hour,
            )
            if row is None or tuple(row[1:7]) != expected or float(row[7]) != ticket.reserved_usd:
                raise ValueError("ticket does not match a stored reservation")
            if row[0] != "reserved":
                return
            if not started:
                self._close(conn, ticket, "cancelled", False, None, now)
            elif ticket.agent == "local":
                self._close(conn, ticket, "settled", True, 0.0, now)
            else:
                cost = None if result is None else result.cost_usd
                if cost is not None and math.isfinite(cost):
                    self._close(conn, ticket, "settled", True, cost, now)
                    self._charge(conn, ticket, cost)
                else:
                    self._close(conn, ticket, "unknown", True, None, now)
                    self._charge(conn, ticket, 0.0)

    @staticmethod
    def _close(
        conn: sqlite3.Connection,
        ticket: BudgetTicket,
        status: str,
        started: bool,
        actual: float | None,
        now: str,
    ) -> None:
        conn.execute(
            "UPDATE budget_reservations SET status = ?, started = ?, actual_usd = ?,"
            " settled_at = ? WHERE id = ?",
            (status, int(started), actual, now, ticket.id),
        )

    @staticmethod
    def _charge(conn: sqlite3.Connection, ticket: BudgetTicket, usd: float) -> None:
        conn.execute(
            "INSERT INTO budget_ledger (day, hour, provider, usd, calls) VALUES (?, ?, ?, ?, 1)"
            " ON CONFLICT(day, hour, provider) DO UPDATE SET usd = usd + excluded.usd,"
            " calls = calls + 1",
            (ticket.day.isoformat(), ticket.hour, ticket.agent, usd),
        )
