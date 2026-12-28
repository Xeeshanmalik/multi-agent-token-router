"""M5 shared onboarding and terminal/MCP request records; public imports use contracts."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from agentstack._contract_base import AgentName, Digest, _Record
from agentstack._contract_models import RoutingDecision, TaskStatus
from agentstack._stats_models import StatsReport


class InitChange(_Record):
    """One reviewed generated file operation, bound to its previous exact bytes."""

    path: str = Field(min_length=1, max_length=240)
    operation: Literal["create", "replace", "symlink", "preserve"]
    before_sha256: Digest | None = None
    content: str | None = Field(default=None, max_length=131072)
    target: str | None = None
    executable: bool = False

    @field_validator("path")
    @classmethod
    def _relative(cls, value: str) -> str:
        if Path(value).is_absolute() or ".." in Path(value).parts or "\\" in value or "\0" in value:
            raise ValueError("generated path must stay relative")
        return value


class InitPlan(_Record):
    """Pure initialization plan; applying it rechecks ownership and byte preconditions."""

    root: Path
    changes: list[InitChange] = Field(max_length=16)
    verify_candidates: list[str] = Field(default_factory=list)
    suggested_verify: str | None = None
    initialized: bool = False
    warnings: list[str] = Field(default_factory=list)


class InitResult(_Record):
    """Only paths/status, never unrelated file contents."""

    root: Path
    written: list[str] = Field(default_factory=list)
    preserved: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SurfaceRequest(_Record):
    """Tool inputs grant no approval, repository changes or new budget authority."""

    action: Literal["route", "delegate", "status", "brief", "merge", "stats"]
    task: str | None = Field(default=None, min_length=1, max_length=8192)
    agent: AgentName | None = None
    readonly: bool = Field(default=False, strict=True)
    task_id: str | None = Field(default=None, min_length=1, max_length=64)
    since: str = "7d"

    @model_validator(mode="after")
    def _required(self) -> Self:
        if self.action in ("route", "delegate") and (self.task is None or not self.task.strip()):
            raise ValueError("task is required")
        if self.action in ("brief", "merge") and self.task_id is None:
            raise ValueError("task_id is required")
        return self


class ApprovalRequest(_Record):
    """One runtime-generated human confirmation, never a task-supplied boolean."""

    action: str = Field(max_length=2000)
    cost: str = Field(max_length=1000)


class SurfaceEvent(_Record):
    """Bounded local progress, without raw transcripts or secret input."""

    phase: Literal["routing", "routed", "running", "completed", "failed"]
    message: str = Field(max_length=1000)
    agent: AgentName | None = None


class TaskView(_Record):
    """A projection with no provider session IDs, transcripts or mutable workspace handles."""

    task_id: str
    status: TaskStatus
    agent: AgentName | None = None
    summary: str = Field(default="", max_length=2000)
    files_changed: list[str] = Field(default_factory=list, max_length=100)
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cost_unknown: bool = False


class BriefView(_Record):
    """A bounded rendition allowed by the requesting surface's egress policy."""

    task_id: str
    revision: int
    text: str = Field(max_length=6000)


class SurfaceResponse(_Record):
    """Typed terminal/MCP response; approval-required is distinct from execution success."""

    ok: bool
    needs_approval: bool = False
    message: str = Field(default="", max_length=2000)
    decision: RoutingDecision | None = None
    task: TaskView | None = None
    tasks: list[TaskView] = Field(default_factory=list)
    brief: BriefView | None = None
    stats: StatsReport | None = None

    @model_validator(mode="after")
    def _approval(self) -> Self:
        if self.ok and self.needs_approval:
            raise ValueError("approval-required is not execution success")
        return self
