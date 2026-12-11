"""Pure rules for context transitions and session reuse. Everything here fails closed."""

from agentstack.contracts import (
    ContextConflictError,
    SessionBinding,
    SessionIdentity,
    TaskContextState,
)

MAX_SESSIONS = 100


def check_transition(
    current: TaskContextState | None,
    proposed: TaskContextState,
    expected_revision: int | None,
) -> None:
    """Raise ContextConflictError if `proposed` may not follow `current`.

    This is an early refusal; the store's compare-and-swap still guards against races.
    """
    if expected_revision is None:
        if current is not None or proposed.revision != 0:
            raise ContextConflictError("create-only save, but context already exists")
    elif current is None or not (current.revision == expected_revision == proposed.revision):
        raise ContextConflictError("context revision is stale")
    if current is not None and current.privacy_locked and not proposed.privacy_locked:
        raise ContextConflictError("a privacy lock cannot be cleared")
    _check_brief(current, proposed)


def _check_brief(current: TaskContextState | None, proposed: TaskContextState) -> None:
    old = None if current is None else current.brief
    new = proposed.brief
    if old is None:
        if new is not None and new.revision != 1:
            raise ContextConflictError("the first adopted brief must be revision 1")
        return
    if new is None:
        raise ContextConflictError("the active brief cannot be cleared")
    if new.revision == old.revision:
        if new.content_sha256 != old.content_sha256:
            raise ContextConflictError("the active brief revision cannot change contents")
    elif new.revision != old.revision + 1:
        raise ContextConflictError("a brief may only advance by one revision")


def binding_problem(state: TaskContextState, binding: SessionBinding) -> str | None:
    """Return why `binding` is not usable with `state`, or None if it is."""
    brief = state.brief
    if brief is None:
        return "no brief has been adopted"
    if state.privacy_locked and binding.identity.agent != "local":
        return "privacy-locked context cannot use a cloud session"
    if binding.brief_revision > brief.revision:
        return "session refers to a future brief revision"
    if binding.brief_revision == brief.revision and binding.context_digest != brief.content_sha256:
        return "session digest does not match the active brief"
    return None


def resumable_session(state: TaskContextState, identity: SessionIdentity) -> str | None:
    """Return the session id for exactly this identity, or None if reuse is not provably safe."""
    matches = [b for b in state.sessions if b.identity == identity]
    if len(matches) != 1:
        return None
    binding = matches[0]
    shared = [b for b in state.sessions if b.session_id == binding.session_id]
    if len(shared) != 1 or binding_problem(state, binding) is not None:
        return None
    return binding.session_id
