"""L2 local classifier (§5.6): one strict-schema local call, with a labelled heuristic fallback.

Input is the task text, the git status summary and at most ~2k tokens of repo-map excerpt;
never file contents or transcripts. The call uses `reasoning_effort=off` and the caller's
absolute monotonic deadline. Any model, schema or deadline failure, or a missing client, yields
a deterministic heuristic result labelled `classifier=heuristic`; nothing here calls the cloud.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

from agentstack.config import ReasoningEffort
from agentstack.contracts import ClassifierOutput, RoutingContext
from agentstack.director import routing_keywords as kw
from agentstack.director.routing_secrets import redact
from agentstack.llm.local_client import CancelToken, DeadlineExceededError, LocalClientError

T = TypeVar("T", bound=BaseModel)

RATIONALE_WORDS = 25
CHARS_PER_TOKEN = 4
REPO_MAP_TOKENS = 2000
STATUS_CHARS = 2000
TASK_CHARS = 8000
HEURISTIC_CONFIDENCE = 0.5
EFFORT: ReasoningEffort = "off"

SYSTEM_PROMPT = (
    "You classify software-engineering tasks for a router. Reply with JSON matching the schema.\n"
    "complexity: 1 short question, 2 small local edit, 3 multi-file change, "
    "4 design-heavy change, 5 epic needing parallel subtasks.\n"
    "est_files_touched: files likely edited. context_tokens: repository context needed.\n"
    "risk: high for security, auth, data loss, migrations or concurrency.\n"
    "confidence: 0 to 1. rationale: at most 25 words."
)


class JsonChat(Protocol):
    """The part of `LocalClient` the classifier uses."""

    def chat_json(
        self,
        messages: list[dict[str, str]],
        model_cls: type[T],
        *,
        effort: ReasoningEffort,
        cancel: CancelToken | None = None,
        deadline: float | None = None,
    ) -> T:
        """Run one strict-schema call and return the validated model."""
        ...


@dataclass(frozen=True)
class Classification:
    """A classifier result and how it was produced."""

    output: ClassifierOutput
    layer: Literal["classifier", "heuristic"]
    note: str


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    newline = cut.rfind("\n")
    return (cut[:newline] if newline > limit // 2 else cut) + "\n[truncated]"


def build_messages(
    task_text: str, context: RoutingContext, *, tier1_hint: bool
) -> list[dict[str, str]]:
    """Build the classifier prompt from task text, status summary and a clipped repo map."""
    sections = [f"Task:\n{_clip(task_text, TASK_CHARS)}"]
    if context.status_summary:
        sections.append(f"Git status:\n{_clip(context.status_summary, STATUS_CHARS)}")
    if context.repo_map_excerpt:
        excerpt = _clip(context.repo_map_excerpt, REPO_MAP_TOKENS * CHARS_PER_TOKEN)
        sections.append(f"Repo map excerpt:\n{excerpt}")
    if tier1_hint:
        sections.append("Hint: this looks like a small mechanical edit (tier 1).")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def clip_rationale(text: str) -> str:
    """Redact secrets and keep at most `RATIONALE_WORDS` words."""
    return " ".join(redact(text).split()[:RATIONALE_WORDS])


def classify(
    client: JsonChat | None,
    task_text: str,
    context: RoutingContext,
    *,
    tier1_hint: bool,
    deadline: float,
    monotonic: Callable[[], float] = time.monotonic,
) -> Classification:
    """Classify with one local call before `deadline`, or fall back to the heuristic."""
    if client is None:
        return _fallback(task_text, context, tier1_hint, "no local client")
    if monotonic() >= deadline:
        return _fallback(task_text, context, tier1_hint, "deadline already passed")
    messages = build_messages(task_text, context, tier1_hint=tier1_hint)
    try:
        output = client.chat_json(messages, ClassifierOutput, effort=EFFORT, deadline=deadline)
    except DeadlineExceededError:
        return _fallback(task_text, context, tier1_hint, "local model timed out")
    except LocalClientError:
        return _fallback(
            task_text, context, tier1_hint, "local model unavailable or invalid output"
        )
    clipped = output.model_copy(update={"rationale": clip_rationale(output.rationale)})
    return Classification(clipped, "classifier", "classifier=local")


def _fallback(
    task_text: str, context: RoutingContext, tier1_hint: bool, cause: str
) -> Classification:
    output = heuristic(task_text, context, tier1_hint=tier1_hint)
    return Classification(output, "heuristic", f"classifier=heuristic ({cause})")


_TASK_TYPES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rf"\b(?:{pattern})", re.IGNORECASE))
    for name, pattern in (
        ("review", r"review"),
        ("audit", r"audit"),
        ("test", r"tests?\b|testing"),
        ("bugfix", r"fix|bugs?\b|crash|broken|errors?\b"),
        ("refactor", r"refactor|rename|clean ?up"),
        ("docs", r"docstrings?|readme|documentation|docs\b|comments?\b"),
        ("ops", r"deploy|docker|release|pipeline|ci\b"),
        ("research", r"investigate|research|compare"),
        ("feature", r"add\b|implement|build|create|support"),
    )
)


def _task_type(text: str) -> str:
    for name, pattern in _TASK_TYPES:
        if pattern.search(text):
            return name
    return "question" if kw.is_question(text) else "edit"


def heuristic(task_text: str, context: RoutingContext, *, tier1_hint: bool) -> ClassifierOutput:
    """Score a task from keywords and length alone: deterministic and offline."""
    task_type = _task_type(task_text)
    words = kw.word_count(task_text)
    needs_design = bool(kw.DESIGN.search(task_text))
    if kw.EPIC.search(task_text):
        complexity = 5
    elif needs_design:
        complexity = 4
    elif task_type == "question" and words < 40:
        complexity = 1
    elif tier1_hint or task_type in ("docs", "edit"):
        complexity = 2
    else:
        complexity = 3
    sensitive = bool(kw.SENSITIVE_CODE.search(task_text))
    risk: Literal["low", "medium", "high"] = (
        "high" if sensitive else "medium" if complexity >= 4 else "low"
    )
    return ClassifierOutput.model_validate(
        {
            "task_type": task_type,
            "complexity": complexity,
            "est_files_touched": max(len(context.paths), 1),
            "needs_design": needs_design,
            "context_tokens": context.context_tokens,
            "risk": risk,
            "multimodal": context.multimodal,
            "confidence": HEURISTIC_CONFIDENCE,
            "rationale": f"heuristic: {task_type} by keywords, {words} words",
        }
    )
