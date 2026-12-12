"""ContextSessions: CAS conflicts, scoped resume, sticky privacy and fail-closed behavior.

The store is an in-memory fake following docs/m4-interfaces.md. Real atomic persistence is
the coordinator's adapter and is not covered here.
"""

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_m4_brief_fakes import make_pack

from agentstack.context.state import ContextSessions
from agentstack.contracts import (
    BriefReference,
    ContextConflictError,
    ContextSessionService,
    SessionBinding,
    SessionIdentity,
    TaskContextState,
    TokenEstimate,
)

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class FakeStore:
    """CAS store holding serialized state, so every read is a fresh copy."""

    def __init__(self, *task_ids: str) -> None:
        self.rows: dict[str, str | None] = {t: None for t in task_ids}
        self.saves = 0

    def get_context(self, task_id: str) -> TaskContextState | None:
        row = self.rows[task_id]
        return None if row is None else TaskContextState.model_validate_json(row)

    def save_context(
        self, state: TaskContextState, *, expected_revision: int | None
    ) -> TaskContextState:
        current = self.get_context(state.task_id)
        actual = None if current is None else current.revision
        if actual != expected_revision:
            raise ContextConflictError("stale")
        stored = state.model_copy(update={"revision": state.revision + 1})
        self.rows[state.task_id] = stored.model_dump_json()
        self.saves += 1
        return stored


def brief(revision: int = 1, text: str | None = None, task_id: str = "t1") -> BriefReference:
    return BriefReference(
        task_id=task_id,
        revision=revision,
        path=Path(f"/nonexistent/r{revision}.md"),
        content_sha256=sha(text or f"brief-{revision}"),
        tokens=TokenEstimate(value=1, method="estimate", identity="fake"),
    )


def identity(**changes: object) -> SessionIdentity:
    base: dict[str, object] = {
        "task_id": "t1",
        "agent": "codex",
        "role": "worker",
        "workspace": Path("/work/t1"),
        "model_id": "model-1",
        "cli_version": "1.2.3",
        "privacy_digest": sha("privacy"),
    }
    return SessionIdentity.model_validate({**base, **changes})


def binding(
    who: SessionIdentity | None = None, session: str = "sess-1", revision: int = 1
) -> SessionBinding:
    return SessionBinding(
        identity=who or identity(),
        session_id=session,
        context_digest=sha(f"brief-{revision}"),
        brief_revision=revision,
        updated_at=NOW,
    )


def adopted(store: FakeStore, **fields: object) -> TaskContextState:
    """Create context with brief revision 1 adopted."""
    state = TaskContextState.model_validate({"task_id": "t1", "brief": brief(), **fields})
    return ContextSessions(store).save(state, expected_revision=None)


def remembered(store: FakeStore) -> TaskContextState:
    state = adopted(store)
    return ContextSessions(store).remember("t1", binding(), expected_revision=state.revision)


# -- saving ---------------------------------------------------------------------------------


def test_service_satisfies_the_frozen_port() -> None:
    assert isinstance(ContextSessions(FakeStore()), ContextSessionService)


def test_constructor_and_load_write_nothing() -> None:
    store = FakeStore("t1")
    assert ContextSessions(store).load("t1") is None
    assert store.saves == 0


def test_load_of_a_missing_task_raises_key_error() -> None:
    with pytest.raises(KeyError):
        ContextSessions(FakeStore()).load("ghost")


def test_create_only_save_refuses_existing_context() -> None:
    store = FakeStore("t1")
    adopted(store)
    with pytest.raises(ContextConflictError):
        ContextSessions(store).save(TaskContextState(task_id="t1"), expected_revision=None)


@pytest.mark.parametrize("field", ["brief", "selection", "sessions"])
def test_save_revalidates_cross_task_model_copy_updates(field: str) -> None:
    store = FakeStore("t1")
    changes: dict[str, object] = {
        "brief": brief(task_id="t2"),
        "selection": make_pack("t2"),
        "sessions": [binding(who=identity(task_id="t2"))],
    }
    invalid = TaskContextState(task_id="t1").model_copy(update={field: changes[field]})
    with pytest.raises(ValueError, match="same task"):
        ContextSessions(store).save(invalid, expected_revision=None)
    assert store.rows["t1"] is None
    assert store.saves == 0


def test_save_revalidates_a_mutated_session_list() -> None:
    store = FakeStore("t1")
    state = TaskContextState(task_id="t1")
    state.sessions.append(binding(who=identity(task_id="t2")))
    with pytest.raises(ValueError, match="same task"):
        ContextSessions(store).save(state, expected_revision=None)
    assert store.rows["t1"] is None
    assert store.saves == 0


def test_stale_save_fails_and_preserves_the_winner() -> None:
    store = FakeStore("t1")
    sessions = ContextSessions(store)
    base = adopted(store)
    winner = sessions.remember("t1", binding(), expected_revision=base.revision)
    with pytest.raises(ContextConflictError):
        sessions.save(base, expected_revision=base.revision)
    assert sessions.load("t1") == winner
    assert store.saves == 2  # the stale save was not retried


def test_losing_a_race_inside_the_store_is_reported_not_retried() -> None:
    class Racing(FakeStore):
        def save_context(
            self, state: TaskContextState, *, expected_revision: int | None
        ) -> TaskContextState:
            self.saves += 1
            raise ContextConflictError("someone else got there first")

    store = Racing("t1")
    with pytest.raises(ContextConflictError):
        ContextSessions(store).save(TaskContextState(task_id="t1"), expected_revision=None)
    assert store.saves == 1


def test_conflict_leaves_other_tasks_untouched() -> None:
    store = FakeStore("t1", "t2")
    sessions = ContextSessions(store)
    other = sessions.save(TaskContextState(task_id="t2"), expected_revision=None)
    state = adopted(store)
    with pytest.raises(ContextConflictError):
        sessions.save(state, expected_revision=99)
    assert sessions.load("t2") == other


def test_privacy_lock_cannot_be_cleared() -> None:
    store = FakeStore("t1")
    state = adopted(store, privacy_locked=True)
    unlocked = state.model_copy(update={"privacy_locked": False})
    with pytest.raises(ContextConflictError, match="privacy"):
        ContextSessions(store).save(unlocked, expected_revision=state.revision)


def test_brief_advances_by_exactly_one_revision() -> None:
    store = FakeStore("t1")
    state = adopted(store)
    sessions = ContextSessions(store)
    skip = state.model_copy(update={"brief": brief(3)})
    with pytest.raises(ContextConflictError, match="one revision"):
        sessions.save(skip, expected_revision=state.revision)
    forward = state.model_copy(update={"brief": brief(2)})
    assert sessions.save(forward, expected_revision=state.revision).brief == brief(2)


@pytest.mark.parametrize(
    ("replacement", "message"),
    [(None, "cleared"), (brief(1, "different bytes"), "cannot change contents")],
)
def test_active_brief_cannot_be_cleared_or_rewritten(
    replacement: BriefReference | None, message: str
) -> None:
    store = FakeStore("t1")
    state = adopted(store)
    with pytest.raises(ContextConflictError, match=message):
        ContextSessions(store).save(
            state.model_copy(update={"brief": replacement}), expected_revision=state.revision
        )


def test_first_adopted_brief_must_be_revision_one() -> None:
    state = TaskContextState(task_id="t1", brief=brief(2))
    with pytest.raises(ContextConflictError, match="revision 1"):
        ContextSessions(FakeStore("t1")).save(state, expected_revision=None)


def test_a_losing_candidate_does_not_block_a_later_valid_one() -> None:
    store = FakeStore("t1")
    sessions = ContextSessions(store)
    state = adopted(store)
    winner = sessions.save(
        state.model_copy(update={"brief": brief(2, "winner")}), expected_revision=state.revision
    )
    with pytest.raises(ContextConflictError):
        sessions.save(
            state.model_copy(update={"brief": brief(2, "loser")}),
            expected_revision=state.revision,
        )
    later = winner.model_copy(update={"brief": brief(3)})
    assert sessions.save(later, expected_revision=winner.revision).brief == brief(3)


# -- resume ---------------------------------------------------------------------------------


def test_exact_identity_resumes_after_restart() -> None:
    store = FakeStore("t1")
    remembered(store)
    assert ContextSessions(store).resume("t1", identity()) == "sess-1"


@pytest.mark.parametrize(
    "change",
    [
        {"agent": "claude"},
        {"role": "review"},
        {"workspace": Path("/work/other")},
        {"model_id": "model-2"},
        {"cli_version": "9.9.9"},
        {"privacy_digest": sha("other scope")},
        {"task_id": "t2"},
    ],
)
def test_any_identity_difference_prevents_resume(change: dict[str, object]) -> None:
    store = FakeStore("t1", "t2")
    remembered(store)
    assert ContextSessions(store).resume("t1", identity(**change)) is None


@pytest.mark.parametrize("alias", ["unknown", "default", "same"])
def test_unvalidated_unresolved_aliases_never_resume(alias: str) -> None:
    store = FakeStore("t1")
    remembered(store)
    forged = SessionIdentity.model_construct(**{**identity().model_dump(), "model_id": alias})
    assert ContextSessions(store).resume("t1", forged) is None


def test_no_identity_and_missing_task_never_resume() -> None:
    sessions = ContextSessions(FakeStore("t1"))
    assert sessions.resume("t1", None) is None
    assert sessions.resume("ghost", identity(task_id="ghost")) is None


def test_corrupt_stored_state_never_resumes() -> None:
    store = FakeStore("t1")
    remembered(store)
    store.rows["t1"] = '{"task_id": "t1", "revision": -4}'
    assert ContextSessions(store).resume("t1", identity()) is None


def test_older_binding_resumes_on_a_newer_compatible_brief() -> None:
    store = FakeStore("t1")
    state = remembered(store)
    sessions = ContextSessions(store)
    sessions.save(state.model_copy(update={"brief": brief(2)}), expected_revision=state.revision)
    assert sessions.resume("t1", identity()) == "sess-1"


@pytest.mark.parametrize(
    "bad",
    [
        binding(revision=5),  # from the future
        binding().model_copy(update={"context_digest": sha("corrupt")}),
    ],
)
def test_future_revision_or_wrong_digest_never_resumes(bad: SessionBinding) -> None:
    store = FakeStore("t1")
    adopted(store, sessions=[bad])
    assert ContextSessions(store).resume("t1", identity()) is None


def test_duplicate_bindings_never_resume() -> None:
    store = FakeStore("t1")
    adopted(store, sessions=[binding(), binding(session="sess-2")])
    assert ContextSessions(store).resume("t1", identity()) is None


def test_session_id_shared_across_scopes_never_resumes() -> None:
    store = FakeStore("t1")
    adopted(store, sessions=[binding(), binding(identity(role="review"))])
    assert ContextSessions(store).resume("t1", identity()) is None


def test_no_adopted_brief_never_resumes() -> None:
    store = FakeStore("t1")
    ContextSessions(store).save(
        TaskContextState(task_id="t1", sessions=[binding()]), expected_revision=None
    )
    assert ContextSessions(store).resume("t1", identity()) is None


@pytest.mark.parametrize(
    ("agent", "expected"), [("claude", None), ("codex", None), ("google", None), ("local", "s")]
)
def test_privacy_locked_context_only_resumes_local_sessions(
    agent: str, expected: str | None
) -> None:
    store = FakeStore("t1")
    who = identity(agent=agent)
    adopted(store, sessions=[binding(who, "s")], privacy_locked=True)
    assert ContextSessions(store).resume("t1", who) == expected


# -- remember -------------------------------------------------------------------------------


def test_remember_replaces_only_that_identity() -> None:
    store = FakeStore("t1")
    sessions = ContextSessions(store)
    state = remembered(store)
    reviewer = identity(role="review", agent="claude")
    state = sessions.remember("t1", binding(reviewer, "rev-1"), expected_revision=state.revision)
    state = sessions.remember("t1", binding(session="sess-2"), expected_revision=state.revision)
    assert {b.session_id for b in state.sessions} == {"rev-1", "sess-2"}


def test_remember_with_a_stale_revision_conflicts() -> None:
    store = FakeStore("t1")
    state = remembered(store)
    with pytest.raises(ContextConflictError):
        ContextSessions(store).remember(
            "t1", binding(session="late"), expected_revision=state.revision - 1
        )
    assert ContextSessions(store).resume("t1", identity()) == "sess-1"


def test_remember_needs_an_adopted_brief() -> None:
    with pytest.raises(ValueError, match="no brief"):
        ContextSessions(FakeStore("t1")).remember("t1", binding(), expected_revision=None)


def test_remember_refuses_a_cloud_session_on_a_locked_context() -> None:
    store = FakeStore("t1")
    state = adopted(store, privacy_locked=True)
    with pytest.raises(ValueError, match="privacy"):
        ContextSessions(store).remember("t1", binding(), expected_revision=state.revision)


def test_remember_refuses_another_tasks_binding() -> None:
    store = FakeStore("t1")
    state = adopted(store)
    with pytest.raises(ValueError, match="different task"):
        ContextSessions(store).remember(
            "t1", binding(identity(task_id="t2")), expected_revision=state.revision
        )


def test_remember_refuses_a_session_id_bound_elsewhere() -> None:
    store = FakeStore("t1")
    state = remembered(store)
    with pytest.raises(ValueError, match="different scope"):
        ContextSessions(store).remember(
            "t1", binding(identity(role="review")), expected_revision=state.revision
        )


def test_remember_never_evicts_when_the_session_list_is_full() -> None:
    store = FakeStore("t1")
    full = [binding(identity(model_id=f"m{i}"), f"s{i}") for i in range(100)]
    state = adopted(store, sessions=full)
    with pytest.raises(ValueError, match="limit"):
        ContextSessions(store).remember("t1", binding(), expected_revision=state.revision)
    loaded = ContextSessions(store).load("t1")
    assert loaded is not None
    assert len(loaded.sessions) == 100
