"""`BriefBuilder`: create, update, render and persist bounded task briefs (§5.8).

Authoritative content (goal, acceptance criteria, constraints) is copied exactly and never
replaced by an update. Local compression happens here, in `create`/`update`; each revision's
`local_usage` covers only the calls made for that revision. Transcripts are never ingested.
"""

from collections.abc import Sequence
from pathlib import Path

from agentstack.context.brief_compress import Compressor, combine_usage
from agentstack.context.brief_files import write_revision
from agentstack.context.brief_render import render_brief
from agentstack.contracts import (
    BriefDocument,
    BriefReference,
    BriefUpdate,
    ContextBudgetError,
    ContextLimits,
    ContextPack,
    ContextReference,
    LocalTextService,
    RenderedBrief,
    TaskSpec,
    TokenCounter,
)

_MAX_ITEMS = 50
_GOAL_CHARS = 8192


def _dedupe(items: Sequence[str]) -> list[str]:
    """Drop blanks and repeats (ignoring case and spacing), keeping first occurrences."""
    seen: set[str] = set()
    unique: list[str] = []
    for item in items:
        key = " ".join(item.split()).casefold()
        if key and key not in seen:
            seen.add(key)
            unique.append(item.strip())
    return unique


def _unique_refs(refs: Sequence[ContextReference]) -> list[ContextReference]:
    return list({(r.path, r.lines.start, r.lines.end): r for r in refs}.values())


class BriefBuilder:
    """Satisfies `contracts.BriefService`. Constructing it has no side effects."""

    def __init__(
        self,
        local: LocalTextService | None,
        counter: TokenCounter,
        *,
        limits: ContextLimits = ContextLimits(),  # noqa: B008 - frozen contract signature
    ) -> None:
        self._local = local
        self._counter = counter
        self._limits = limits

    def create(
        self,
        task: TaskSpec,
        selection: ContextPack,
        *,
        acceptance: Sequence[str] = (),
        constraints: Sequence[str] = (),
        deadline: float | None,
    ) -> BriefDocument:
        """Create revision one; raise ContextBudgetError if the requirements cannot fit."""
        if selection.task_id != task.id:
            raise ValueError("selection belongs to a different task")
        if len(task.text) > _GOAL_CHARS:
            raise ContextBudgetError("the task text is too long to be a brief goal")
        document = BriefDocument(
            task_id=task.id,
            revision=1,
            goal=task.text,
            acceptance=list(acceptance),
            relevant=_unique_refs(selection.references),
            constraints=list(constraints),
            local_usage=combine_usage([]),  # revision one needs no model call
        )
        self.render(document)
        return document

    def update(
        self,
        brief: BriefDocument,
        update: BriefUpdate,
        *,
        deadline: float | None,
    ) -> BriefDocument:
        """Return the next revision. A privacy lock, once set, is never cleared."""
        if update.selection is not None and update.selection.task_id != brief.task_id:
            raise ValueError("selection belongs to a different task")
        compressor = Compressor(self._local, self._counter, deadline)
        findings = _dedupe([*brief.findings, *update.findings])[-_MAX_ITEMS:]
        failure = brief.last_failure
        if update.last_failure is not None:
            failure = compressor.failure(update.last_failure)
        findings = compressor.findings(findings)
        relevant = brief.relevant
        if update.selection is not None:
            relevant = _unique_refs(update.selection.references)
        document = BriefDocument(
            task_id=brief.task_id,
            revision=brief.revision + 1,
            goal=brief.goal,
            acceptance=brief.acceptance,
            relevant=relevant,
            constraints=brief.constraints,
            findings=findings,
            decisions=_dedupe([*brief.decisions, *update.decisions])[-_MAX_ITEMS:],
            last_failure=failure,
            open_questions=_dedupe([*brief.open_questions, *update.open_questions])[-_MAX_ITEMS:],
            privacy_locked=brief.privacy_locked or update.privacy_locked,
            local_usage=compressor.usage,
        )
        self.render(document)
        return document

    def render(self, brief: BriefDocument) -> RenderedBrief:
        """Render all eight sections within the token and byte budgets; no model calls."""
        return render_brief(brief, self._counter, self._limits)

    def persist(self, project_dir: Path, brief: BriefDocument) -> BriefReference:
        """Store this revision immutably; repeating with the same content is a no-op."""
        rendered = self.render(brief)
        path = write_revision(project_dir, brief.task_id, brief.revision, rendered)
        return BriefReference(
            task_id=brief.task_id,
            revision=brief.revision,
            path=path,
            content_sha256=rendered.content_sha256,
            tokens=rendered.tokens,
        )
