"""L1 deterministic policy (§5.5): ordered rules that narrow the candidate agents.

1. Privacy locks to local, with no cloud fallback. 2-3. Budget and availability arrive already
applied as `eligible`. 4. A forced `@agent` survives only if still allowed. 5. A short question
with no file reference is a tier 0 local answer. 6. Long context, images or a repo sweep prefer
the Google agent, read-only. 7. Review/explain/audit set read-only; docstring/typo/format/
commit-message/lint suggest tier 1 to the classifier (a hint, not a lock).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentstack.config import Config
from agentstack.contracts import AGENT_NAMES, AgentName, RouteHint, RoutingContext, RunOptions
from agentstack.director import routing_keywords as kw
from agentstack.director.privacy import PrivacyVerdict, check_privacy
from agentstack.director.routing_refs import extract_references, is_file_like

SHORT_QUESTION_WORDS = 40


@dataclass(frozen=True)
class RuleOutcome:
    """The public hint plus the internal signals the router acts on."""

    hint: RouteHint
    privacy: PrivacyVerdict
    tier0: bool
    prefer_google: bool
    tier1_hint: bool


def evaluate(
    task_text: str,
    context: RoutingContext,
    options: RunOptions,
    eligible: Sequence[AgentName],
    config: Config,
) -> RuleOutcome:
    """Apply rules 1-7 in order and return the narrowed hint with routing signals."""
    reasons: list[str] = []
    allowed = [agent for agent in AGENT_NAMES if agent in set(eligible)]
    reasons += [
        f"{a} excluded: unavailable or over budget" for a in AGENT_NAMES if a not in allowed
    ]

    privacy = check_privacy(task_text, context, config.privacy)
    if privacy.local_only:
        reasons += [f"privacy: {reason}" for reason in privacy.reasons]
        reasons.append("privacy lock: local only, no cloud fallback")
        if "local" not in allowed:
            reasons.append("privacy lock: local agent unavailable, so no route is permitted")
        allowed = [a for a in allowed if a == "local"]

    forced = _forced(options.forced_agent, allowed, privacy, reasons)

    readonly = options.readonly
    if options.readonly:
        reasons.append("read-only requested")
    elif kw.READONLY.search(task_text):
        readonly = True
        reasons.append("read-only: review/explain/audit request")

    tier0 = (
        forced is None
        and kw.is_question(task_text)
        and kw.word_count(task_text) < SHORT_QUESTION_WORDS
        and not _has_file_reference(task_text, context)
    )
    if tier0:
        reasons.append("short question without file references: tier 0 local answer")

    prefer_google = _prefers_google(task_text, context, config, reasons)
    if prefer_google and forced is None and not tier0 and "google" in allowed:
        readonly = True

    tier1_hint = bool(kw.TIER1_HINT.search(task_text))
    if tier1_hint:
        reasons.append("hint: small mechanical edit suggests tier 1")
    hint = RouteHint(allowed=allowed, forced=forced, readonly=readonly, reasons=reasons)
    return RuleOutcome(hint, privacy, tier0, prefer_google, tier1_hint)


def _forced(
    agent: AgentName | None,
    allowed: list[AgentName],
    privacy: PrivacyVerdict,
    reasons: list[str],
) -> AgentName | None:
    if agent is None:
        return None
    if agent in allowed:
        reasons.append(f"@{agent} honored")
        return agent
    if privacy.local_only and agent != "local":
        reasons.append(f"@{agent} not honored: privacy lock requires the local agent")
    else:
        reasons.append(f"@{agent} not honored: unavailable or over budget")
    return None


def _has_file_reference(task_text: str, context: RoutingContext) -> bool:
    if context.paths:
        return True
    for ref in extract_references(task_text):
        if is_file_like(ref) or _exists(context.repo_root, ref):
            return True
    return False


def _exists(repo_root: Path, ref: str) -> bool:
    try:
        return (repo_root / ref).exists()
    except (OSError, ValueError):
        return True


def _prefers_google(
    task_text: str, context: RoutingContext, config: Config, reasons: list[str]
) -> bool:
    signals: list[str] = []
    if context.context_tokens > config.routing.long_context_tokens:
        signals.append("long context")
    if context.multimodal:
        signals.append("images attached")
    if kw.REPO_SWEEP.search(task_text):
        signals.append("repository sweep")
    if signals:
        reasons.append(f"{', '.join(signals)}: prefer the Google agent, read-only")
    return bool(signals)
