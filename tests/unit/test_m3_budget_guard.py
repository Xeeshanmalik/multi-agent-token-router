"""BudgetGuard: preview, atomic reservation, settlement, windows and crash safety."""

import math
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_m3_storage_factories import make_record, make_result, make_task

from agentstack.config import Budgets, ProviderLimits
from agentstack.contracts import BudgetDeniedError
from agentstack.director.budget import BudgetGuard
from agentstack.telemetry.db import SqliteTelemetryStore

V1 = Path(__file__).parents[1] / "fixtures" / "telemetry_v1.sql"
NOON = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, when: datetime = NOON) -> None:
        self.when = when

    def __call__(self) -> datetime:
        return self.when


def _limits(claude: float, codex: float = 100, google: float = 100) -> ProviderLimits:
    return ProviderLimits(claude=claude, codex=codex, google=google)


def _config(day: float = 10.0, calls: float = 40, task: float = 3.0) -> Budgets:
    return Budgets(usd_per_day=_limits(day), calls_per_hour=_limits(calls), per_task_usd_max=task)


def _guard(
    tmp_path: Path, config: Budgets | None = None, clock: Clock | None = None
) -> BudgetGuard:
    return BudgetGuard(tmp_path / "t.db", config or _config(), now=clock or Clock())


def _register(tmp_path: Path, *task_ids: str, max_usd: float = 3.0) -> None:
    store = SqliteTelemetryStore(tmp_path / "t.db")
    for tid in task_ids:
        store.begin(make_task(tid), make_record(tid, max_usd=max_usd))


def _row(tmp_path: Path, sql: str) -> tuple:  # type: ignore[type-arg]
    return sqlite3.connect(tmp_path / "t.db").execute(sql).fetchone()  # type: ignore[no-any-return]


# -- construction and preview ---------------------------------------------------------------


def test_constructor_and_preview_create_no_database(tmp_path: Path) -> None:
    guard = _guard(tmp_path)
    snap = guard.preview("t1", {"claude": 1.0, "local": 0.0}, 3.0)
    assert snap.allowed == ["local", "claude"]
    assert not (tmp_path / "t.db").exists()
    assert snap.task_remaining_usd == 3.0


@pytest.mark.parametrize("bad", [None, math.nan, math.inf, -1.0])
def test_preview_rejects_unknown_nonfinite_or_negative_cloud_estimates(
    tmp_path: Path, bad: float | None
) -> None:
    snap = _guard(tmp_path).preview("t1", {"claude": bad, "local": None}, 3.0)
    assert snap.allowed == ["local"]
    assert "unknown or invalid" in snap.reasons["claude"]


def test_preview_zero_task_cap_blocks_cloud_but_not_local(tmp_path: Path) -> None:
    snap = _guard(tmp_path).preview("t1", {"claude": 0.0, "local": 0.0}, 0.0)
    assert snap.allowed == ["local"]
    assert "no paid dispatch" in snap.reasons["claude"]


def test_preview_does_not_change_a_legacy_database_and_fails_cloud_closed(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.executescript(V1.read_text())
    conn.commit()
    conn.close()
    snap = _guard(tmp_path).preview("t1", {"claude": 1.0, "local": 0.0}, 3.0)
    assert snap.allowed == ["local"]
    assert "needs migration" in snap.reasons["claude"]
    assert _row(tmp_path, "PRAGMA user_version") == (1,)


def test_preview_sees_existing_reservations_without_creating_any(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(day=2.0))
    guard.reserve("t1", 1, "claude", 1.5, 3.0)
    snap = guard.preview("t1", {"claude": 1.0}, 3.0)
    assert snap.allowed == []
    assert "daily limit" in snap.reasons["claude"]
    assert _row(tmp_path, "SELECT COUNT(*) FROM budget_reservations") == (1,)


# -- reservation limits ---------------------------------------------------------------------


def test_reserve_requires_a_registered_task(tmp_path: Path) -> None:
    with pytest.raises(BudgetDeniedError, match="not registered"):
        _guard(tmp_path).reserve("ghost", 1, "claude", 1.0, 3.0)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -0.5])
def test_reserve_rejects_invalid_cloud_estimate(tmp_path: Path, bad: float) -> None:
    _register(tmp_path, "t1")
    with pytest.raises(BudgetDeniedError, match="unknown or invalid"):
        _guard(tmp_path).reserve("t1", 1, "claude", bad, 3.0)


def test_day_usd_boundary_exact_fit_allowed_then_denied(tmp_path: Path) -> None:
    _register(tmp_path, "a", "b")
    guard = _guard(tmp_path, _config(day=2.0))
    guard.reserve("a", 1, "claude", 2.0, 3.0)
    with pytest.raises(BudgetDeniedError, match="daily limit"):
        guard.reserve("b", 1, "claude", 0.01, 3.0)


def test_day_limit_is_per_provider_and_resets_next_day(tmp_path: Path) -> None:
    _register(tmp_path, "a", "b")
    clock = Clock()
    guard = _guard(tmp_path, _config(day=1.0), clock)
    guard.reserve("a", 1, "claude", 1.0, 3.0)
    guard.reserve("a", 2, "codex", 1.0, 3.0)  # a different provider has its own budget
    clock.when += timedelta(days=1)
    guard.reserve("b", 1, "claude", 1.0, 3.0)


def test_hour_call_limit_and_next_hour(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    clock = Clock()
    guard = _guard(tmp_path, _config(calls=2), clock)
    guard.reserve("t1", 1, "claude", 0.1, 3.0)
    guard.reserve("t1", 2, "claude", 0.1, 3.0)
    with pytest.raises(BudgetDeniedError, match="hourly call limit"):
        guard.reserve("t1", 3, "claude", 0.1, 3.0)
    clock.when += timedelta(hours=1)
    guard.reserve("t1", 3, "claude", 0.1, 3.0)


def test_task_cap_is_cumulative_across_workers_and_reviewers(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    guard.reserve("t1", 1, "codex", 1.0, 2.0)
    guard.reserve("t1", 2, "claude", 1.0, 2.0, role="review")
    with pytest.raises(BudgetDeniedError, match="task cap"):
        guard.reserve("t1", 3, "codex", 0.01, 2.0)


def test_persisted_task_cap_is_never_raised_by_a_later_call(tmp_path: Path) -> None:
    _register(tmp_path, "t1", max_usd=1.0)
    guard = _guard(tmp_path)
    with pytest.raises(BudgetDeniedError, match=r"task cap 1\.00"):
        guard.reserve("t1", 1, "claude", 1.5, 3.0)


def test_zero_cap_allows_no_paid_dispatch_but_local_runs(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    with pytest.raises(BudgetDeniedError, match="no paid dispatch"):
        guard.reserve("t1", 1, "claude", 0.0, 0.0)
    assert guard.reserve("t1", 2, "local", 0.0, 0.0).reserved_usd == 0.0


def test_local_inference_is_free_and_consumes_no_cloud_quota(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(day=0.0, calls=0))
    for n in range(1, 6):
        ticket = guard.reserve("t1", n, "local", 99.0, 3.0)
        assert ticket.reserved_usd == 0.0
        guard.settle(ticket, make_result(None), started=True)
    assert _row(tmp_path, "SELECT COUNT(*) FROM budget_ledger") == (0,)


def test_duplicate_attempt_number_is_denied(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    guard.reserve("t1", 1, "codex", 0.1, 3.0)
    with pytest.raises(BudgetDeniedError, match="already reserved"):
        guard.reserve("t1", 1, "claude", 0.1, 3.0)


def test_naive_clock_is_refused(tmp_path: Path) -> None:
    guard = BudgetGuard(tmp_path / "t.db", _config(), now=lambda: datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="timezone-aware"):
        guard.preview("t1", {"claude": 1.0}, 1.0)


# -- settlement -----------------------------------------------------------------------------


def test_settle_known_cost_charges_ledger_once_and_is_idempotent(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    ticket = guard.reserve("t1", 1, "claude", 1.0, 3.0)
    for _ in range(3):
        guard.settle(ticket, make_result(0.4), started=True)
    assert _row(tmp_path, "SELECT usd, calls FROM budget_ledger") == (0.4, 1)
    assert _row(tmp_path, "SELECT status, actual_usd FROM budget_reservations") == ("settled", 0.4)


def test_never_started_work_releases_its_reservation(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(day=1.0, calls=1))
    ticket = guard.reserve("t1", 1, "claude", 1.0, 3.0)
    guard.settle(ticket, None, started=False)
    guard.settle(ticket, None, started=False)
    guard.reserve("t1", 2, "claude", 1.0, 3.0)  # day USD and the call slot were refunded
    assert _row(tmp_path, "SELECT COUNT(*) FROM budget_ledger") == (0,)


def test_started_unknown_cost_keeps_liability_and_charges_one_call(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(day=2.0, calls=2))
    ticket = guard.reserve("t1", 1, "claude", 1.5, 3.0)
    guard.settle(ticket, make_result(None), started=True)
    guard.settle(ticket, make_result(None), started=True)
    assert _row(tmp_path, "SELECT status, actual_usd FROM budget_reservations") == ("unknown", None)
    assert _row(tmp_path, "SELECT usd, calls FROM budget_ledger") == (0.0, 1)
    with pytest.raises(BudgetDeniedError, match="daily limit"):  # 1.5 still held, not zero
        guard.reserve("t1", 2, "claude", 1.0, 3.0)
    guard.reserve("t1", 2, "claude", 0.4, 3.0)  # one call used of two: the call is not doubled


def test_started_without_any_result_is_unknown_not_zero(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    ticket = guard.reserve("t1", 1, "claude", 1.0, 3.0)
    guard.settle(ticket, None, started=True)
    assert _row(tmp_path, "SELECT status FROM budget_reservations") == ("unknown",)


def test_overrun_is_recorded_unclipped_and_blocks_further_admission(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    ticket = guard.reserve("t1", 1, "claude", 0.5, 3.0)
    guard.settle(ticket, make_result(2.0), started=True)
    assert _row(tmp_path, "SELECT actual_usd FROM budget_reservations") == (2.0,)
    assert _row(tmp_path, "SELECT usd FROM budget_ledger") == (2.0,)
    with pytest.raises(BudgetDeniedError, match="exceeded a reservation"):
        guard.reserve("t1", 2, "codex", 0.1, 3.0)
    assert guard.preview("t1", {"codex": 0.1}, 3.0).allowed == []


def test_overrun_beyond_the_cap_leaves_no_remaining_budget(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(task=1.0))
    ticket = guard.reserve("t1", 1, "claude", 0.5, 1.0)
    guard.settle(ticket, make_result(2.5), started=True)
    assert guard.preview("t1", {"local": 0.0}, 1.0).task_remaining_usd == 0.0


def test_crash_orphan_reservation_stays_conservative_across_restart(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    _guard(tmp_path, _config(day=1.0)).reserve("t1", 1, "claude", 1.0, 3.0)  # never settled
    restarted = _guard(tmp_path, _config(day=1.0))
    with pytest.raises(BudgetDeniedError, match="daily limit"):
        restarted.reserve("t1", 2, "claude", 0.5, 3.0)


def test_settle_rejects_a_forged_ticket(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path)
    ticket = guard.reserve("t1", 1, "claude", 1.0, 3.0)
    forged = ticket.model_copy(update={"reserved_usd": 0.0})
    with pytest.raises(ValueError, match="does not match"):
        guard.settle(forged, make_result(0.0), started=True)


def test_review_and_failed_dispatch_costs_count_toward_the_task(tmp_path: Path) -> None:
    _register(tmp_path, "t1")
    guard = _guard(tmp_path, _config(task=2.0))
    worker = guard.reserve("t1", 1, "codex", 1.0, 2.0)
    guard.settle(worker, make_result(0.8, ok=False), started=True)  # failed dispatch still costs
    review = guard.reserve("t1", 2, "claude", 1.0, 2.0, role="review")
    guard.settle(review, make_result(1.0), started=True)
    assert guard.preview("t1", {"claude": 0.3}, 2.0).allowed == []
    assert guard.preview("t1", {"claude": 0.1}, 2.0).task_remaining_usd == pytest.approx(0.2)


# -- legacy data and concurrency ------------------------------------------------------------


def test_legacy_unknown_cloud_cost_today_fails_that_provider_closed(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.executescript(V1.read_text())
    conn.execute(
        "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status)"
        " VALUES ('old', 'r', '2026-12-09T08:00:00+00:00', 'd', 'passed')"
    )
    conn.execute(
        "INSERT INTO attempts (task_id,n,agent,tier,readonly,duration_s,ok)"
        " VALUES ('old',1,'claude',3,0,1,1)"
    )
    conn.commit()
    conn.close()
    _register(tmp_path, "t1")  # the coordinator migration upgrades the file
    snap = _guard(tmp_path).preview("t1", {"claude": 0.1, "codex": 0.1}, 3.0)
    assert snap.allowed == ["codex"]
    assert "unreconciled" in snap.reasons["claude"]
    with pytest.raises(BudgetDeniedError, match="unreconciled"):
        _guard(tmp_path).reserve("t1", 1, "claude", 0.1, 3.0)


def test_legacy_unknown_cost_from_a_past_day_does_not_block(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.executescript(V1.read_text())
    conn.execute(
        "INSERT INTO tasks (id, repo_hash, created_at, text_hash, status)"
        " VALUES ('old', 'r', '2026-11-01T08:00:00+00:00', 'd', 'passed')"
    )
    conn.execute(
        "INSERT INTO attempts (task_id,n,agent,tier,readonly,duration_s,ok)"
        " VALUES ('old',1,'claude',3,0,1,1)"
    )
    conn.commit()
    conn.close()
    _register(tmp_path, "t1")
    assert _guard(tmp_path).preview("t1", {"claude": 0.1}, 3.0).allowed == ["claude"]


def test_simultaneous_independent_clients_cannot_overspend(tmp_path: Path) -> None:
    clients = 12
    _register(tmp_path, *[f"t{i}" for i in range(clients)])
    barrier = threading.Barrier(clients)
    wins: list[int] = []
    denied: list[int] = []

    def worker(i: int) -> None:
        guard = _guard(tmp_path, _config(day=3.0))  # each client has its own connections
        barrier.wait()
        try:
            guard.reserve(f"t{i}", 1, "claude", 1.0, 3.0)
            wins.append(i)
        except BudgetDeniedError:
            denied.append(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert (len(wins), len(denied)) == (3, clients - 3)
    assert _row(tmp_path, "SELECT SUM(reserved_usd) FROM budget_reservations") == (3.0,)
