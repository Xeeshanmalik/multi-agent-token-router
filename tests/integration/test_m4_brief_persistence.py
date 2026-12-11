"""B2 briefs/sessions across the coordinator's real atomic JsonTaskStore adapter."""

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "unit"))

from test_m3_storage_factories import make_attempt
from test_m4_brief_fakes import FakeCounter, make_pack, make_task
from test_m4_context_state_sessions import identity, sha

from agentstack.context.briefs import BriefBuilder
from agentstack.context.state import ContextSessions
from agentstack.contracts import (
    BriefReference,
    BriefUpdate,
    ContextConflictError,
    SessionBinding,
    TaskContextState,
    TaskRecord,
    TaskStatus,
)
from agentstack.workspace.state import JsonTaskStore

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _record(project: Path, task_id: str = "t1") -> TaskRecord:
    return TaskRecord(
        id=task_id,
        repo_root=project,
        created_at=NOW,
        updated_at=NOW,
        text_hash=sha(task_id),
        max_usd=1,
        summary="existing lifecycle summary",
        known_cost_usd=0.25,
        verified_fingerprint=sha("verified code"),
    )


def _adopt(project: Path) -> tuple[BriefBuilder, BriefReference, TaskContextState]:
    store = JsonTaskStore(project)
    store.put(_record(project))
    builder = BriefBuilder(None, FakeCounter())
    document = builder.create(make_task(), make_pack(), deadline=None)
    reference = builder.persist(project, document)
    context = ContextSessions(store).save(
        TaskContextState(task_id="t1", brief=reference), expected_revision=None
    )
    return builder, reference, context


def test_real_restart_retains_session_and_stale_lifecycle_put_preserves_context(
    tmp_path: Path,
) -> None:
    builder, first, state = _adopt(tmp_path)
    store = JsonTaskStore(tmp_path)
    before_binding = store.get("t1")
    who = identity(workspace=tmp_path / "owned-workspace")
    binding = SessionBinding(
        identity=who,
        session_id="fake-scoped-session",
        context_digest=first.content_sha256,
        brief_revision=1,
        updated_at=NOW,
    )
    state = ContextSessions(store).remember("t1", binding, expected_revision=state.revision)
    attempt = make_attempt()
    store.put(
        before_binding.model_copy(update={"status": TaskStatus.RUNNING, "attempts": [attempt]})
    )
    assert JsonTaskStore(tmp_path).get("t1").context == state

    document = builder.create(make_task(), make_pack(), deadline=None)
    updated = builder.update(document, BriefUpdate(findings=["fresh finding"]), deadline=None)
    second = builder.persist(tmp_path, updated)
    adopted = ContextSessions(JsonTaskStore(tmp_path)).save(
        state.model_copy(update={"brief": second}), expected_revision=state.revision
    )
    restarted = JsonTaskStore(tmp_path)
    assert ContextSessions(restarted).resume("t1", who) == "fake-scoped-session"
    record = restarted.get("t1")
    assert record.context == adopted
    assert record.status == TaskStatus.RUNNING
    assert record.attempts == [attempt]
    assert record.model_dump(
        exclude={"context", "status", "attempts"}
    ) == before_binding.model_dump(exclude={"context", "status", "attempts"})
    assert first.path.read_bytes() != second.path.read_bytes()


def test_real_concurrent_candidates_adopt_once_without_losing_another_task(
    tmp_path: Path,
) -> None:
    builder, first, initial = _adopt(tmp_path)
    store = JsonTaskStore(tmp_path)
    other = _record(tmp_path, "t2")
    store.put(other)
    document = builder.create(make_task(), make_pack(), deadline=None)
    candidates = [
        builder.persist(
            tmp_path, builder.update(document, BriefUpdate(findings=[finding]), deadline=None)
        )
        for finding in ("candidate A", "candidate B")
    ]
    barrier = Barrier(2)

    def adopt(reference: BriefReference) -> TaskContextState | None:
        sessions = ContextSessions(JsonTaskStore(tmp_path))
        barrier.wait(timeout=5)
        try:
            return sessions.save(
                initial.model_copy(update={"brief": reference}),
                expected_revision=initial.revision,
            )
        except ContextConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(adopt, candidates))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    assert JsonTaskStore(tmp_path).get_context("t1") == winners[0]
    assert JsonTaskStore(tmp_path).get("t2") == other
    assert first.path.is_file()
    assert all(candidate.path.is_file() for candidate in candidates)


def test_real_persisted_privacy_lock_survives_restart_and_status_updates(tmp_path: Path) -> None:
    _, _, initial = _adopt(tmp_path)
    store = JsonTaskStore(tmp_path)
    state = ContextSessions(store).save(
        initial.model_copy(update={"privacy_locked": True}), expected_revision=initial.revision
    )
    store.put(store.get("t1").model_copy(update={"summary": "public-looking summary"}))
    restarted = ContextSessions(JsonTaskStore(tmp_path))
    assert restarted.load("t1") == state
    with pytest.raises(ContextConflictError, match="privacy"):
        restarted.save(
            state.model_copy(update={"privacy_locked": False}), expected_revision=state.revision
        )
    assert JsonTaskStore(tmp_path).get_context("t1") == state
