"""M4 context/brief/session records; contracts.py is the mandatory public facade."""

import hashlib
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from pydantic import AwareDatetime, Field, field_validator, model_validator

from agentstack._contract_base import AgentName, AttemptRole, CommitId, Digest, _Record

ContextMode = Literal["baseline", "brief"]
EvidenceKind = Literal["fake", "live", "unverified"]


class TokenUsage(_Record):
    """Counts preserve unknowns; no_calls is the explicit zero-work case."""

    input_tokens: int | None = Field(default=None, ge=0, strict=True)
    output_tokens: int | None = Field(default=None, ge=0, strict=True)
    method: Literal["reported", "tokenizer", "estimate", "unknown", "no_calls"] = "unknown"
    identity: str | None = None

    @model_validator(mode="after")
    def _truthful(self) -> Self:
        counts = (self.input_tokens, self.output_tokens)
        if self.method == "unknown" and counts != (None, None):
            raise ValueError("unknown usage cannot contain invented counts")
        if self.method == "no_calls" and counts != (0, 0):
            raise ValueError("no_calls requires explicit zero counts")
        if self.method not in ("unknown", "no_calls") and counts == (None, None):
            raise ValueError("missing counts must be labeled unknown")
        return self


class TokenEstimate(_Record):
    """Budget counter output, explicitly separate from provider usage measurements."""

    value: int = Field(ge=0, strict=True)
    method: Literal["tokenizer", "estimate", "byte_upper_bound"]
    identity: str = Field(min_length=1, max_length=200)


class LocalTextResult(_Record):
    """Local-only compression output and its observed or unknown usage."""

    text: str = Field(max_length=65536)
    usage: TokenUsage = Field(default_factory=TokenUsage)


class LineRange(_Record):
    """Inclusive one-based source lines."""

    start: int = Field(ge=1)
    end: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end < self.start:
            raise ValueError("line range ends before it starts")
        return self


def _relative(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or value == "."
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in value
        or "\0" in value
        or path.as_posix() != value
    ):
        raise ValueError("expected a canonical repository-relative file path")
    return value


class MapSymbol(_Record):
    """A bounded structural symbol, never a copied source body."""

    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=80)
    lines: LineRange


class MapFile(_Record):
    """Known content digest/line count, or an explicitly uninspected file."""

    path: str
    language: str = Field(min_length=1, max_length=80)
    content_sha256: Digest | None = None
    line_count: int | None = Field(default=None, ge=0)
    parser: Literal["python_ast", "tree_sitter", "lexical", "uninspected"]
    symbols: list[MapSymbol] = Field(default_factory=list, max_length=1000)
    purpose: str = Field(default="", max_length=300)
    skipped_reason: str | None = None

    _path = field_validator("path")(_relative)

    @model_validator(mode="after")
    def _inspected(self) -> Self:
        if "\n" in self.purpose or "\r" in self.purpose:
            raise ValueError("purpose must be one line")
        if self.parser == "uninspected":
            if not self.skipped_reason or self.symbols:
                raise ValueError("uninspected file needs a reason and cannot claim symbols")
        elif self.content_sha256 is None or self.line_count is None:
            raise ValueError("inspected files need a digest and line count")
        if self.symbols and (
            self.line_count is None or any(s.lines.end > self.line_count for s in self.symbols)
        ):
            raise ValueError("symbol range exceeds file")
        return self


class ContextLimits(_Record):
    """Fixed preparation limits; agents do not introduce configuration keys."""

    max_files: int = Field(default=2000, ge=1, le=20000)
    max_file_bytes: int = Field(default=1 << 20, ge=1, le=4 << 20)
    max_total_bytes: int = Field(default=16 << 20, ge=1, le=64 << 20)
    purpose_tokens: int = Field(default=40, ge=1, le=100)
    brief_tokens: int = Field(default=1500, ge=128, le=1500)
    brief_bytes: int = Field(default=6000, ge=512, le=6000)


class RepositoryMap(_Record):
    """A snapshot is bound to repository, contents, parser and local summarizer identities."""

    repo_root: Path
    base_commit: CommitId
    snapshot_id: Digest
    parser_identity: str = Field(min_length=1, max_length=300)
    summarizer_identity: str = Field(min_length=1, max_length=300)
    files: list[MapFile] = Field(default_factory=list, max_length=20000)
    complete: bool
    warnings: list[str] = Field(default_factory=list)
    local_usage: TokenUsage = Field(default_factory=TokenUsage)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len({f.path for f in self.files}) != len(self.files):
            raise ValueError("duplicate map paths")
        if self.complete and any(f.parser == "uninspected" for f in self.files):
            raise ValueError("uninspected files cannot form a complete map")
        return self


class ContextReference(_Record):
    """A digest-bound path/range for a worker to read on demand."""

    path: str
    lines: LineRange
    content_sha256: Digest
    reason: str = Field(min_length=1, max_length=200)

    _path = field_validator("path")(_relative)


class ContextPack(_Record):
    """Selection contains references and provenance, never source bodies."""

    task_id: str = Field(min_length=1, max_length=64)
    snapshot_id: Digest
    references: list[ContextReference] = Field(default_factory=list, max_length=200)
    tokens: TokenEstimate
    complete: bool
    warnings: list[str] = Field(default_factory=list)


class BriefDocument(_Record):
    """The eight required brief sections; rendered budget is enforced by BriefService."""

    task_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)
    goal: str = Field(min_length=1, max_length=8192)
    acceptance: list[str] = Field(default_factory=list)
    relevant: list[ContextReference] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    last_failure: str = Field(default="", max_length=65536)
    open_questions: list[str] = Field(default_factory=list)
    privacy_locked: bool = False
    local_usage: TokenUsage = Field(default_factory=TokenUsage)


class BriefUpdate(_Record):
    """An update cannot silently replace the goal, criteria or constraints."""

    findings: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    last_failure: str | None = Field(default=None, max_length=65536)
    open_questions: list[str] = Field(default_factory=list)
    selection: ContextPack | None = None
    privacy_locked: bool = False


class RenderedBrief(_Record):
    """A bounded rendition; its SHA covers exactly the UTF-8 bytes written/delivered."""

    text: str = Field(max_length=6000)
    content_sha256: Digest
    tokens: TokenEstimate

    @model_validator(mode="after")
    def _bytes(self) -> Self:
        if len(self.text.encode("utf-8")) > 6000:
            raise ValueError("brief exceeds UTF-8 byte bound")
        if self.tokens.value > 1500:
            raise ValueError("brief exceeds declared token bound")
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.content_sha256:
            raise ValueError("brief digest does not match its exact UTF-8 rendition")
        return self


class BriefReference(_Record):
    """Immutable local stored revision, distinct from the coordinator's delivery copy."""

    task_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)
    path: Path
    content_sha256: Digest
    tokens: TokenEstimate


class SessionIdentity(_Record):
    """Unknown model/version identities do not grant session reuse."""

    task_id: str = Field(min_length=1, max_length=64)
    agent: AgentName
    role: AttemptRole
    workspace: Path
    model_id: str = Field(min_length=1, max_length=200)
    cli_version: str = Field(min_length=1, max_length=200)
    privacy_digest: Digest

    @field_validator("model_id", "cli_version")
    @classmethod
    def _known(cls, value: str) -> str:
        if value.strip().lower() in ("unknown", "default", "same", ""):
            raise ValueError("resolved model and version identities are required")
        return value

    @field_validator("workspace")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        if not value.is_absolute() or ".." in value.parts:
            raise ValueError("session workspace must be an absolute normalized path")
        return value


class SessionBinding(_Record):
    """Opaque session IDs are local state only, never token-comparison telemetry."""

    identity: SessionIdentity
    session_id: str = Field(min_length=1, max_length=1000)
    context_digest: Digest
    brief_revision: int = Field(ge=1)
    updated_at: AwareDatetime


class TaskContextState(_Record):
    """State.json stores references/digests, not the brief's task text or transcript."""

    task_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(default=0, ge=0)
    brief: BriefReference | None = None
    selection: ContextPack | None = None
    sessions: list[SessionBinding] = Field(default_factory=list, max_length=100)
    privacy_locked: bool = False

    @model_validator(mode="after")
    def _same_task(self) -> Self:
        values = (
            ([self.brief.task_id] if self.brief else [])
            + ([self.selection.task_id] if self.selection else [])
            + [s.identity.task_id for s in self.sessions]
        )
        if any(value != self.task_id for value in values):
            raise ValueError("context records must belong to the same task")
        return self


class ContextConflictError(RuntimeError):
    """A stale context revision cannot overwrite a concurrent state update."""


class StaleContextError(RuntimeError):
    """A stale/unverifiable repository snapshot cannot supply worker ranges."""


class ContextBudgetError(RuntimeError):
    """Authoritative brief content cannot fit without silently changing user requirements."""
