"""`ContextSelector`: ranked, digest-bound path/line references for a task. Never file bodies."""

import time
from collections.abc import Sequence
from pathlib import Path

from agentstack.context.select_files import readable_files, verify_digest
from agentstack.context.select_rank import Candidate, rank
from agentstack.context.select_search import search
from agentstack.context.select_terms import extract_terms, mentioned_paths
from agentstack.contracts import (
    ContextPack,
    ContextReference,
    RepositoryMap,
    RepositoryMapService,
    StaleContextError,
    TaskSpec,
    TokenCounter,
    TokenEstimate,
)

_MAX_REFERENCES = 200
_MAX_TASK_ID = 64


def render_reference(reference: ContextReference) -> str:
    """The metadata line whose tokens count against the selection budget."""
    lines = reference.lines
    return f"{reference.path}:{lines.start}-{lines.end} {reference.reason}"


class ContextSelector:
    """Satisfies `contracts.ContextSelectionService`."""

    def __init__(
        self, mapper: RepositoryMapService, counter: TokenCounter, *, rg_binary: str = "rg"
    ) -> None:
        self._mapper = mapper
        self._counter = counter
        self._rg = rg_binary

    def select(
        self,
        task: TaskSpec,
        snapshot: RepositoryMap,
        *,
        hints: Sequence[str] = (),
        max_tokens: int = 1200,
        deadline: float | None,
    ) -> ContextPack:
        """Rank ranges for `task` within `max_tokens` of reference metadata.

        The snapshot is validated before ranking and again before returning, and every selected
        file's digest is checked. Raises `StaleContextError` if anything changed or cannot be
        verified before the deadline.
        """
        if len(task.id) > _MAX_TASK_ID:
            raise ValueError(f"task id exceeds {_MAX_TASK_ID} characters")
        if max_tokens < 0:
            raise ValueError("max_tokens must not be negative")
        self._require_fresh(snapshot, deadline)
        root = snapshot.repo_root.resolve()
        files, warnings = readable_files(root, snapshot.files)
        terms = extract_terms(task.text, hints)
        found = search(root, [f.path for f in files], terms, rg_binary=self._rg, deadline=deadline)
        if found.warning:
            warnings.append(found.warning)
        candidates = rank(files, terms, mentioned_paths([task.text, *hints]), found.hits)
        references, tokens, dropped = self._pack(candidates, max_tokens)
        if dropped:
            warnings.append(f"{dropped} lower-ranked range(s) did not fit the budget")
        selected = {r.path for r in references}
        for file in files:
            if file.path in selected:
                verify_digest(root, file)
        self._require_fresh(snapshot, deadline)
        if not snapshot.complete:
            warnings.append("the repository map is incomplete")
        return ContextPack(
            task_id=task.id,
            snapshot_id=snapshot.snapshot_id,
            references=references,
            tokens=tokens,
            complete=snapshot.complete and found.searched and not found.truncated and not dropped,
            warnings=warnings,
        )

    def _require_fresh(self, snapshot: RepositoryMap, deadline: float | None) -> None:
        self._require_time(deadline)
        if not Path(snapshot.repo_root).is_dir():
            raise StaleContextError("the mapped repository no longer exists")
        try:
            fresh = self._mapper.validate(snapshot, deadline=deadline)
        except StaleContextError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise StaleContextError(f"snapshot cannot be verified ({type(exc).__name__})") from exc
        if not fresh:
            raise StaleContextError("the repository changed since it was mapped")
        self._require_time(deadline)

    @staticmethod
    def _require_time(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise StaleContextError("deadline reached before the snapshot could be verified")

    def _pack(
        self, candidates: Sequence[Candidate], max_tokens: int
    ) -> tuple[list[ContextReference], TokenEstimate, int]:
        """Take candidates in rank order until the next one would exceed the budget."""
        references: list[ContextReference] = []
        rendered: list[str] = []
        tokens = self._counter.count("")
        for candidate in candidates[:_MAX_REFERENCES]:
            digest = candidate.file.content_sha256
            if digest is None:
                continue
            reference = ContextReference(
                path=candidate.file.path,
                lines=candidate.lines,
                content_sha256=digest,
                reason=candidate.reason,
            )
            counted = self._counter.count("\n".join([*rendered, render_reference(reference)]))
            if counted.value > max_tokens:
                break
            references.append(reference)
            rendered.append(render_reference(reference))
            tokens = counted
        return references, tokens, len(candidates) - len(references)
