"""Surface projections and MCP egress checks over independently adopted local state."""

import hashlib
from pathlib import Path

from agentstack.config import Config
from agentstack.contracts import BriefView, RoutingContext, TaskRecord, TaskView
from agentstack.director.context_artifacts import read_brief
from agentstack.director.privacy import check_privacy
from agentstack.director.routing_secrets import redact
from agentstack.workspace.state import managed_dir


def brief_text(repo: Path, record: TaskRecord) -> BriefView:
    """Read only the exact bounded immutable revision owned by this project/task."""
    context = record.context
    if context is None or context.brief is None:
        raise ValueError("task has no adopted brief")
    reference = context.brief
    expected = (
        managed_dir(repo)
        / "briefs"
        / record.id
        / (f"r{reference.revision}-{reference.content_sha256}.md")
    )
    if reference.path != expected:
        raise ValueError("brief path does not match its owned revision")
    raw = read_brief(expected)
    if hashlib.sha256(raw).hexdigest() != reference.content_sha256:
        raise ValueError("adopted brief checksum mismatch")
    return BriefView(task_id=record.id, revision=reference.revision, text=raw.decode("utf-8"))


def external_allowed(repo: Path, record: TaskRecord, config: Config, text: str) -> bool:
    """Unknown/locked history cannot be exported through an external MCP host."""
    context = record.context
    if context is None or context.privacy_locked:
        return False
    try:
        rendition = brief_text(repo, record)
        paths = [ref.path for ref in context.selection.references] if context.selection else []
        paths += [path for attempt in record.attempts for path in attempt.result.files_changed]
        root = (
            record.workspace.path if record.workspace and record.workspace.path.is_dir() else repo
        )
        verdict = check_privacy(
            text + "\n" + rendition.text,
            RoutingContext(
                repo_root=root,
                paths=paths,
                base_commit=record.workspace.base_commit if record.workspace else None,
            ),
            config.privacy,
        )
        return not verdict.local_only
    except (OSError, RuntimeError, ValueError):
        return False


def task_view(repo: Path, record: TaskRecord, config: Config, *, external: bool) -> TaskView:
    """Project metadata is safe by default; result text/files need positive egress evidence."""
    changed = sorted({path for a in record.attempts for path in a.result.files_changed})
    allowed = not external or external_allowed(
        repo, record, config, record.summary + "\n" + "\n".join(changed)
    )
    return TaskView(
        task_id=record.id,
        status=record.status,
        agent=record.decision.agent if record.decision else None,
        summary=redact(record.summary)[:2000]
        if allowed
        else "Result retained locally by privacy policy.",
        files_changed=[redact(p) for p in changed[:100]] if allowed else [],
        cost_usd=None if record.has_unknown_cost else record.known_cost_usd,
        cost_unknown=record.has_unknown_cost,
    )
