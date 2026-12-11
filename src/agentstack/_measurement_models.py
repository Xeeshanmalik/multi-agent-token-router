"""M4 metadata-only comparison records; import public names through contracts.py."""

from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from agentstack._context_models import ContextMode, EvidenceKind, TokenUsage
from agentstack._contract_base import AgentName, AttemptRole, CommitId, Digest, _Record

ComparisonStatus = Literal[
    "comparable",
    "missing_baseline",
    "missing_brief",
    "failed",
    "unknown_usage",
    "provenance_mismatch",
    "duplicate",
]


class ExecutionIdentity(_Record):
    """Actual attempt identity; missing CLI/model provenance remains unknown."""

    agent: AgentName
    role: AttemptRole
    tier: int = Field(ge=0, le=3)
    model_id: str | None = Field(default=None, max_length=200)
    cli_version: str | None = Field(default=None, max_length=200)


class ContextRunOptions(_Record):
    """Coordinator-only experiment metadata; no live-call consent is implied."""

    mode: ContextMode = "brief"
    experiment_id: str | None = Field(default=None, min_length=1, max_length=64)
    sample_id: str | None = Field(default=None, min_length=1, max_length=64)
    evidence: EvidenceKind = "unverified"

    @model_validator(mode="after")
    def _paired_ids(self) -> Self:
        if (self.experiment_id is None) != (self.sample_id is None):
            raise ValueError("experiment and sample IDs must be supplied together")
        return self


class ContextMeasurement(_Record):
    """No prompts, paths, brief text, session IDs or transcripts enter global telemetry."""

    experiment_id: str = Field(min_length=1, max_length=64)
    sample_id: str = Field(min_length=1, max_length=64)
    task_id: str = Field(min_length=1, max_length=64)
    mode: ContextMode
    evidence: EvidenceKind
    created_at: AwareDatetime
    repo_hash: Digest
    base_commit: CommitId
    task_hash: Digest
    configuration_hash: Digest
    execution: list[ExecutionIdentity] = Field(max_length=128)
    provider_usage: TokenUsage
    packing_usage: TokenUsage
    completed: bool
    passed: bool

    @model_validator(mode="after")
    def _finished(self) -> Self:
        if self.passed and not self.completed:
            raise ValueError("an incomplete observation cannot be passed")
        if self.passed and not self.execution:
            raise ValueError("a passed observation requires actual execution identity")
        return self


class TokenComparisonPair(_Record):
    """Savings exist only for comparable records, never unknown/missing/failed pairs."""

    sample_id: str
    baseline: ContextMeasurement | None = None
    brief: ContextMeasurement | None = None
    status: ComparisonStatus
    baseline_tokens: int | None = Field(default=None, ge=0)
    brief_tokens: int | None = Field(default=None, ge=0)
    saved_tokens: int | None = None
    note: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _valid_pair(self) -> Self:
        for mode, record in (("baseline", self.baseline), ("brief", self.brief)):
            if record is not None and (record.mode != mode or record.sample_id != self.sample_id):
                raise ValueError("comparison mode/sample identity mismatch")
        if self.status == "comparable":
            if self.baseline is None or self.brief is None:
                raise ValueError("comparable pair requires both observations")
            if self.baseline_tokens is None or self.brief_tokens is None:
                raise ValueError("comparable pair requires known totals")
            if self.saved_tokens != self.baseline_tokens - self.brief_tokens:
                raise ValueError("savings must equal baseline minus brief")
        elif self.saved_tokens is not None:
            raise ValueError("incomparable pairs cannot claim savings")
        return self


class TokenComparisonReport(_Record):
    """Complete data is not milestone acceptance; fake evidence always stays fake."""

    experiment_id: str
    evidence: EvidenceKind
    pairs: list[TokenComparisonPair]
    complete: bool
    baseline_tokens: int | None = Field(default=None, ge=0)
    brief_tokens: int | None = Field(default=None, ge=0)
    saved_tokens: int | None = None
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len({p.sample_id for p in self.pairs}) != len(self.pairs):
            raise ValueError("report cannot hide duplicate sample rows")
        for pair in self.pairs:
            for record in (pair.baseline, pair.brief):
                if record is not None and (
                    record.experiment_id != self.experiment_id or record.evidence != self.evidence
                ):
                    raise ValueError("reports cannot mix experiment/evidence identities")
        if self.complete:
            if not self.pairs or any(p.status != "comparable" for p in self.pairs):
                raise ValueError("complete report requires all pairs comparable")
            if self.baseline_tokens is None or self.brief_tokens is None:
                raise ValueError("complete report requires known aggregate totals")
            if self.baseline_tokens != sum(p.baseline_tokens or 0 for p in self.pairs):
                raise ValueError("baseline report total disagrees with its known pair totals")
            if self.brief_tokens != sum(p.brief_tokens or 0 for p in self.pairs):
                raise ValueError("brief report total disagrees with its known pair totals")
            if self.saved_tokens != self.baseline_tokens - self.brief_tokens:
                raise ValueError("report savings must equal baseline minus brief")
        elif any(
            value is not None
            for value in (self.baseline_tokens, self.brief_tokens, self.saved_tokens)
        ):
            raise ValueError("incomplete report cannot claim aggregate totals or savings")
        return self
