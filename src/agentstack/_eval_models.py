"""Coordinator-owned M6 golden input and metadata-only result records."""

from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

from agentstack._adaptive_models import Cost, Count, Rate
from agentstack._context_models import EvidenceKind
from agentstack._contract_base import CommitId, Digest, _Record

GoldenId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
GoldenStatus = Literal["passed", "failed", "refused", "cancelled", "error", "skipped"]
GoldenErrorCode = Literal[
    "none",
    "verification_declined",
    "runtime_error",
    "cancelled",
    "unverified",
    "invalid_ref",
    "budget_refused",
    "privacy_refused",
    "execution_error",
]


class GoldenCase(_Record):
    """One task at a pinned local commit; input contains no budget or model authority."""

    id: GoldenId
    task: str = Field(min_length=1, max_length=16384)
    repo_ref: CommitId
    verify: str = Field(min_length=1, max_length=4096)
    cheapest_tier: int = Field(ge=0, le=3, strict=True)
    readonly: StrictBool = False

    @field_validator("task", "verify")
    @classmethod
    def _bounded_text(cls, value: str, info: ValidationInfo) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("invalid golden text")
        if len(value.encode("utf-8")) > (4096 if info.field_name == "verify" else 16384):
            raise ValueError("golden text exceeds byte budget")
        return value


class GoldenSet(_Record):
    """Fully parsed manifest with its exact bytes' digest."""

    version: Literal[1] = 1
    cases: tuple[GoldenCase, ...] = Field(min_length=1, max_length=100)
    manifest_digest: Digest

    @field_validator("version", mode="before")
    @classmethod
    def _version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("unsupported golden version")
        return value

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("duplicate golden case IDs")
        return self


class GoldenRunRecord(_Record):
    """Run identity is immutable; running may advance to a single terminal status."""

    run_id: GoldenId
    created_at: AwareDatetime
    evidence: EvidenceKind
    manifest_digest: Digest
    repo_hash: Digest
    status: Literal["running", "completed", "cancelled", "failed", "refused"]
    total_cases: int = Field(ge=1, le=100, strict=True)


class GoldenExecutionRequest(_Record):
    """Validated case; the injected executor separately checks its approved batch identity."""

    run_id: GoldenId
    case: GoldenCase


class GoldenExecutionResult(_Record):
    """Authoritative executor receipt; None is unobserved, not a successful zero."""

    task_id: str | None = Field(default=None, min_length=1, max_length=160)
    evidence: EvidenceKind = "unverified"
    status: GoldenStatus
    executed: StrictBool = False
    initial_tier: int | None = Field(default=None, ge=0, le=3, strict=True)
    final_tier: int | None = Field(default=None, ge=0, le=3, strict=True)
    verified_pass: StrictBool | None = None
    known_cost_usd: Cost = 0.0
    has_unknown_cost: StrictBool = False
    tokens_in: Count | None = None
    tokens_out: Count | None = None
    duration_s: Cost = 0.0
    error_code: GoldenErrorCode = "none"

    @model_validator(mode="after")
    def _verification(self) -> Self:
        if self.verified_pass is True and (not self.executed or self.status != "passed"):
            raise ValueError("verified pass requires executed successful case")
        return self


class GoldenCaseResult(GoldenExecutionResult):
    """Execution receipt bound to one run/case and its supplied reference tier."""

    run_id: GoldenId
    case_id: GoldenId
    cheapest_tier: int = Field(ge=0, le=3, strict=True)


class GoldenEvaluationReport(_Record):
    """Bounded case receipts and separately labeled routing/pass/cost aggregates."""

    run: GoldenRunRecord
    cases: tuple[GoldenCaseResult, ...] = Field(default=(), max_length=100)
    executed_count: Count = 0
    passed_count: Count = 0
    known_spend_usd: Cost = 0.0
    has_unknown_cost: StrictBool = False
    tokens_in: Count | None = None
    tokens_out: Count | None = None
    routing_accuracy: Rate | None = None
    over_routing_rate: Rate | None = None
    under_routing_rate: Rate | None = None
    pass_rate: Rate | None = None
