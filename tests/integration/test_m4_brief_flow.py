"""Brief lifecycle across real files: create, persist, adopt, update, adopt, resume.

Brief files are real; the state store is an in-memory stand-in for the coordinator's atomic
adapter, so this does not prove state.json persistence or restart.
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "unit"))

from test_m4_brief_fakes import FakeCounter, FakeLocal, make_pack, make_task
from test_m4_context_state_sessions import FakeStore, identity

from agentstack.context.briefs import BriefBuilder
from agentstack.context.state import ContextSessions
from agentstack.contracts import BriefUpdate, SessionBinding, TaskContextState


def test_session_survives_a_new_brief_revision_and_old_files_stay_intact(tmp_path: Path) -> None:
    builder = BriefBuilder(FakeLocal("cause: race"), FakeCounter())
    store = FakeStore("t1")
    sessions = ContextSessions(store)

    first = builder.create(make_task(), make_pack(), deadline=None)
    ref_one = builder.persist(tmp_path, first)
    state = sessions.save(TaskContextState(task_id="t1", brief=ref_one), expected_revision=None)
    binding = SessionBinding(
        identity=identity(),
        session_id="sess-1",
        context_digest=ref_one.content_sha256,
        brief_revision=1,
        updated_at=datetime(2026, 12, 11, tzinfo=UTC),
    )
    state = sessions.remember("t1", binding, expected_revision=state.revision)
    original = ref_one.path.read_bytes()

    second = builder.update(first, BriefUpdate(last_failure="x\n" * 2000), deadline=None)
    ref_two = builder.persist(tmp_path, second)
    sessions.save(state.model_copy(update={"brief": ref_two}), expected_revision=state.revision)

    assert ref_one.path.read_bytes() == original
    assert "cause: race" in ref_two.path.read_text()
    assert ContextSessions(store).resume("t1", identity()) == "sess-1"
