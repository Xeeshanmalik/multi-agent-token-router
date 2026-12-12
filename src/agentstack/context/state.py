"""`ContextSessions`: scoped session resume over the coordinator's atomic state store (§5.8).

All persistence goes through `ContextStateStore`; this module keeps no files of its own.
Stale saves raise ContextConflictError and are never retried or merged silently.
"""

from agentstack.context.state_rules import (
    MAX_SESSIONS,
    binding_problem,
    check_transition,
    resumable_session,
)
from agentstack.contracts import (
    ContextConflictError,
    ContextStateStore,
    SessionBinding,
    SessionIdentity,
    TaskContextState,
)


class ContextSessions:
    """Satisfies `contracts.ContextSessionService`. Constructing it touches nothing."""

    def __init__(self, store: ContextStateStore) -> None:
        self._store = store

    def load(self, task_id: str) -> TaskContextState | None:
        """Read the stored context; a missing task raises KeyError."""
        state = self._store.get_context(task_id)
        if state is not None and state.task_id != task_id:
            raise ContextConflictError("store returned context for a different task")
        return state

    def save(
        self,
        state: TaskContextState,
        *,
        expected_revision: int | None,
    ) -> TaskContextState:
        """Check the transition, then compare-and-swap. `None` means create-only."""
        # Frozen records still have mutable lists, and model_copy does not validate
        # updates. Rebuild every nested record before granting persistence authority.
        state = TaskContextState.model_validate(state.model_dump())
        check_transition(self.load(state.task_id), state, expected_revision)
        return self._store.save_context(state, expected_revision=expected_revision)

    def resume(self, task_id: str, identity: SessionIdentity | None) -> str | None:
        """Return a session id only for an exact, valid, resolved identity; otherwise None."""
        if identity is None or identity.task_id != task_id:
            return None
        try:
            # Revalidate: records built without validation must not unlock a session.
            wanted = SessionIdentity.model_validate(identity.model_dump())
            state = self.load(task_id)
            if state is None:
                return None
            checked = TaskContextState.model_validate(state.model_dump())
        except (KeyError, ValueError, RuntimeError):
            return None  # missing, corrupt or unreadable state never grants reuse
        return resumable_session(checked, wanted)

    def remember(
        self,
        task_id: str,
        binding: SessionBinding,
        *,
        expected_revision: int | None,
    ) -> TaskContextState:
        """Add or replace the binding for this exact identity, keeping all other bindings.

        Raises ContextConflictError for a stale revision and ValueError for a binding that
        could never be resumed, belongs elsewhere or would exceed the session limit.
        """
        if binding.identity.task_id != task_id:
            raise ValueError("session binding belongs to a different task")
        state = self.load(task_id)
        if state is None:
            raise ValueError("no brief has been adopted")
        if expected_revision != state.revision:
            raise ContextConflictError("context revision is stale")
        problem = binding_problem(state, binding)
        if problem is not None:
            raise ValueError(problem)
        others = [b for b in state.sessions if b.identity != binding.identity]
        if any(b.session_id == binding.session_id for b in others):
            raise ValueError("session id is already bound to a different scope")
        if len(others) >= MAX_SESSIONS:
            raise ValueError("session limit reached; no binding is evicted silently")
        updated = state.model_copy(update={"sessions": [*others, binding]})
        return self.save(updated, expected_revision=expected_revision)
