"""M4 frozen service ports; no component implementation is started by this seed."""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from agentstack._context_models import (
    BriefDocument,
    BriefReference,
    BriefUpdate,
    ContextPack,
    LocalTextResult,
    RenderedBrief,
    RepositoryMap,
    SessionBinding,
    SessionIdentity,
    TaskContextState,
    TokenEstimate,
)
from agentstack._contract_models import TaskSpec
from agentstack._measurement_models import ContextMeasurement, TokenComparisonReport


@runtime_checkable
class TokenCounter(Protocol):
    """An explicit budget estimate or installed tokenizer; never provider usage."""

    def count(self, text: str) -> TokenEstimate:
        """Count a complete rendition with its counter identity and method."""
        ...


@runtime_checkable
class LocalTextService(Protocol):
    """Coordinator-supplied local-only client behind the existing shared FIFO gate."""

    identity: str

    def summarize(self, text: str, *, max_tokens: int, deadline: float | None) -> LocalTextResult:
        """Return bounded local text/usage, or raise; never start a model or call cloud."""
        ...


@runtime_checkable
class RepositoryMapService(Protocol):
    """B1: content-aware map construction/cache and read-only snapshot validation."""

    def build(self, repo: Path, *, deadline: float | None, persist: bool) -> RepositoryMap:
        """Build a bounded map; persist=False creates no cache/state/artifacts."""
        ...

    def validate(self, snapshot: RepositoryMap, *, deadline: float | None) -> bool:
        """Recheck actual contents/inventory, not just HEAD/mtime/size."""
        ...


@runtime_checkable
class ContextSelectionService(Protocol):
    """B3: ranked references only, against a validated map snapshot."""

    def select(
        self,
        task: TaskSpec,
        snapshot: RepositoryMap,
        *,
        hints: Sequence[str] = (),
        max_tokens: int = 1200,
        deadline: float | None,
    ) -> ContextPack:
        """Rank/merge ranges; raise StaleContextError for stale/unverifiable input."""
        ...


@runtime_checkable
class BriefService(Protocol):
    """B2: complete bounded briefs, immutable local revisions, no workspace delivery."""

    def create(
        self,
        task: TaskSpec,
        selection: ContextPack,
        *,
        acceptance: Sequence[str] = (),
        constraints: Sequence[str] = (),
        deadline: float | None,
    ) -> BriefDocument:
        """Create revision one, preserving explicit user criteria/constraints."""
        ...

    def update(
        self,
        brief: BriefDocument,
        update: BriefUpdate,
        *,
        deadline: float | None,
    ) -> BriefDocument:
        """Create the next revision; deduplicate findings and preserve privacy locks."""
        ...

    def render(self, brief: BriefDocument) -> RenderedBrief:
        """Render all eight sections within 1500 counted tokens and 6000 UTF-8 bytes."""
        ...

    def persist(self, project_dir: Path, brief: BriefDocument) -> BriefReference:
        """Persist an immutable revision safely; same-content repeats are idempotent."""
        ...


@runtime_checkable
class ContextStateStore(Protocol):
    """Coordinator-owned atomic state.json extension; constructors/readers create nothing."""

    def get_context(self, task_id: str) -> TaskContextState | None:
        """Read context, returning None if unset; a missing task raises KeyError."""
        ...

    def save_context(
        self,
        state: TaskContextState,
        *,
        expected_revision: int | None,
    ) -> TaskContextState:
        """CAS under the task lock; increment revision or raise ContextConflictError."""
        ...


@runtime_checkable
class ContextSessionService(Protocol):
    """B2: use coordinator persistence, preserving every other TaskRecord field."""

    def load(self, task_id: str) -> TaskContextState | None:
        """Read stored context without mutation."""
        ...

    def save(
        self,
        state: TaskContextState,
        *,
        expected_revision: int | None,
    ) -> TaskContextState:
        """Save through the atomic CAS port; never retry a stale overwrite silently."""
        ...

    def resume(self, task_id: str, identity: SessionIdentity | None) -> str | None:
        """Reuse an exact scoped identity, allowing a newer compatible adopted brief."""
        ...

    def remember(
        self,
        task_id: str,
        binding: SessionBinding,
        *,
        expected_revision: int | None,
    ) -> TaskContextState:
        """Update that exact binding through CAS, preserving unrelated bindings."""
        ...


@runtime_checkable
class ContextMeasurementStore(Protocol):
    """Coordinator-owned metadata-only SQLite v3 extension; B3 never writes DDL."""

    def put(self, record: ContextMeasurement) -> None:
        """Idempotent by task_id; conflicting replacement raises ContextConflictError."""
        ...

    def list(self, *, since: datetime) -> Sequence[ContextMeasurement]:
        """Read existing observations without creating/migrating DBs or probing agents."""
        ...


@runtime_checkable
class TokenComparisonService(Protocol):
    """B3: honest grouping/comparability, including failed/missing/unknown observations."""

    def compare(self, records: Sequence[ContextMeasurement]) -> Sequence[TokenComparisonReport]:
        """Group by experiment/evidence and preserve every sample row, never fabricate savings."""
        ...
