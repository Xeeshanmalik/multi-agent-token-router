"""Coordinator-owned common declarations; import public types from contracts.py."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

AgentName = Literal["local", "codex", "google", "claude"]
WorkerStatus = Literal["done", "partial", "failed"]
AttemptRole = Literal["worker", "review", "tier0"]
Usd = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
CommitId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
