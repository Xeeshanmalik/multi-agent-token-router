"""One task's M4 context lifecycle; no transcripts or text-bearing global measurements."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING

from agentstack.adapters.fake import FakeAdapter
from agentstack.config import Config
from agentstack.context.brief_compress import combine_usage
from agentstack.contracts import (
    Adapter,
    AgentName,
    AgentResult,
    AttemptRole,
    BriefDocument,
    BriefService,
    BriefUpdate,
    ContextMeasurement,
    ContextMeasurementStore,
    ContextPack,
    ContextRunOptions,
    ContextSelectionService,
    ContextSessionService,
    ExecutionIdentity,
    RepositoryMap,
    RepositoryMapService,
    SessionBinding,
    SessionIdentity,
    TaskContextState,
    TaskSpec,
    TaskStatus,
    TokenUsage,
)
from agentstack.director.context_artifacts import check_artifact, deliver
from agentstack.director.context_conventions import safe_convention_links
from agentstack.director.privacy import check_privacy
from agentstack.workspace.git import git

if TYPE_CHECKING:
    from agentstack.director.orchestration_state import RunState


def digest(text: str) -> str:
    """Hash exact UTF-8 metadata without storing its source text in telemetry."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TaskContextFlow:
    """Coordinator-owned per-run context, immutable adoption, privacy and usage accounting."""

    def __init__(
        self,
        state: RunState,
        config: Config,
        *,
        mapper: RepositoryMapService,
        selector: ContextSelectionService,
        briefs: BriefService,
        sessions: ContextSessionService,
        measurements: ContextMeasurementStore,
        adapters: Mapping[tuple[AgentName, int], Adapter],
        identities: Mapping[tuple[AgentName, int], tuple[str, str]],
        options: ContextRunOptions,
    ) -> None:
        self.state, self.config = state, config
        self.mapper, self.selector, self.briefs, self.sessions = mapper, selector, briefs, sessions
        self.measurements, self.adapters, self.identities = measurements, adapters, identities
        self.options = options
        self.snapshot: RepositoryMap | None = None
        self.document: BriefDocument | None = None
        self.pending: list[str] = []
        self.failure: str | None = None
        self.locked = False
        self.usages: list[TokenUsage] = []
        self.delivered = False
        self.executions: list[ExecutionIdentity] = []
        self.base_commit: str | None = None

    def initialize(self) -> None:
        """Build initial context only for real runs; dry-run/plan never enters this method."""
        self.base_commit = git(
            self.state.context.repo_root,
            "rev-parse",
            "HEAD",
            timeout_s=self.state.clock.remaining(),
        ).stdout.strip()
        if self.options.mode == "baseline":
            return
        self.refresh()

    def _privacy(self, text: str) -> None:
        verdict = check_privacy(text, self.state.routing_context(), self.config.privacy)
        self.locked |= verdict.local_only
        if self.locked:
            self.state.context = self.state.context.model_copy(update={"privacy_uncertain": True})
            current = self.sessions.load(self.state.task.id)
            if current is not None and not current.privacy_locked:
                saved = self.sessions.save(
                    current.model_copy(update={"privacy_locked": True}),
                    expected_revision=current.revision,
                )
                self.state.record = self.state.record.model_copy(update={"context": saved})

    def refresh(self) -> None:
        """Rebind ranges to the current worktree and guard raw context before compression."""
        state = self.state
        snapshot = self.mapper.build(
            state.cwd, deadline=state.clock.deadline, persist=state.handle is None
        )
        self.usages.append(snapshot.local_usage)
        self.snapshot = snapshot
        paths = list(dict.fromkeys([*state.context.paths, *(f.path for f in snapshot.files)]))
        conventions = safe_convention_links(state.cwd, snapshot, self.config.privacy)
        # Every mapped path is privacy input: even an unselected purpose may have been
        # generated from sensitive source. An incomplete inventory cannot authorize cloud.
        state.context = state.context.model_copy(
            update={
                "paths": paths,
                "privacy_uncertain": state.context.privacy_uncertain
                or any(
                    f.parser == "uninspected" and f.path not in conventions for f in snapshot.files
                )
                or any("files omitted:" in warning for warning in snapshot.warnings),
            }
        )
        self._privacy(state.task.text + "\n" + "\n".join(f.purpose for f in snapshot.files))
        selection = self.selector.select(
            state.task, snapshot, max_tokens=700, deadline=state.clock.deadline
        )
        if self.document is None:
            self.document = self.briefs.create(state.task, selection, deadline=state.clock.deadline)
            self.document = self.document.model_copy(update={"privacy_locked": self.locked})
        else:
            self.document = self.briefs.update(
                self.document,
                BriefUpdate(
                    selection=selection,
                    privacy_locked=self.locked,
                    findings=self.pending,
                    last_failure=self.failure,
                ),
                deadline=state.clock.deadline,
            )
            self.pending, self.failure = [], None
        self._adopt(selection=selection)

    def _adopt(self, *, selection: ContextPack | None = None) -> None:
        document = self.document
        if document is None:
            return
        state = self.state
        self.usages.append(document.local_usage)
        rendered = self.briefs.render(document)
        reference = self.briefs.persist(state.context.repo_root, document)
        current = self.sessions.load(state.task.id)
        context = current or TaskContextState(task_id=state.task.id)
        # Selection remains a typed record through the document/snapshot boundary.
        changes: dict[str, object] = {"brief": reference, "privacy_locked": self.locked}
        if selection is not None:
            changes["selection"] = selection
        saved = self.sessions.save(
            context.model_copy(update=changes),
            expected_revision=current.revision if current else None,
        )
        state.record = state.record.model_copy(update={"context": saved})
        if state.handle is not None:
            deliver(state.cwd, state.task.id, rendered)
            self.delivered = True

    def assert_intact(self) -> None:
        """Check the active owned rendition before and after each adapter call."""
        context = self.state.record.context
        if self.delivered and context is not None and context.brief is not None:
            check_artifact(self.state.cwd, context.brief)

    def spec(self, text: str) -> TaskSpec:
        """Supply only a brief pointer and task; refresh stale ranges before the next worker."""
        state = self.state
        if self.options.mode == "baseline":
            return state.task.model_copy(update={"text": text, "brief_path": None})
        self.assert_intact()
        if (
            self.snapshot is None
            or self.snapshot.repo_root != state.cwd
            or not self.mapper.validate(self.snapshot, deadline=state.clock.deadline)
        ):
            self.refresh()
        else:
            self.flush()
        assert self.document is not None  # noqa: S101
        rendered = self.briefs.render(self.document)
        if state.handle is not None:
            path = deliver(state.cwd, state.task.id, rendered)
            self.delivered = True
        else:
            context = state.record.context
            assert context is not None  # noqa: S101
            assert context.brief is not None  # noqa: S101
            path = context.brief.path
        return state.task.model_copy(update={"text": text, "brief_path": path})

    def guard_text(self, text: str) -> str:
        """Guard complete current text and uncompressed findings, not just the bounded rendition."""
        raw = "\n".join([text, *self.pending, self.failure or ""])
        self._privacy(raw)
        rendered = self.briefs.render(self.document).text if self.document else ""
        return raw + "\n" + rendered

    def observe(self, result: AgentResult) -> None:
        """Inspect raw structured findings before any local summary can obscure a secret."""
        raw = "\n".join([result.summary, *result.followups])
        self._privacy(raw)
        self.pending.append(raw[:16000])

    def set_failure(self, text: str) -> None:
        """Guard the raw bounded verifier tail before briefing it locally."""
        self._privacy(text)
        self.failure = text[-65536:]

    def flush(self) -> None:
        """Adopt one new brief revision for accumulated structured results/failure evidence."""
        if self.document is None or not (self.pending or self.failure is not None):
            return
        self.assert_intact()
        self.document = self.briefs.update(
            self.document,
            BriefUpdate(
                findings=self.pending,
                last_failure=self.failure,
                privacy_locked=self.locked,
            ),
            deadline=self.state.clock.deadline,
        )
        self.pending, self.failure = [], None
        self._adopt()

    def identity(self, agent: AgentName, role: AttemptRole, tier: int) -> SessionIdentity | None:
        """Resolve only explicit adapter identities; unknown defaults never authorize resume."""
        resolved = self.identities.get((agent, tier))
        if resolved is None:
            return None
        return SessionIdentity(
            task_id=self.state.task.id,
            agent=agent,
            role=role,
            workspace=self.state.cwd.resolve(),
            model_id=resolved[0],
            cli_version=resolved[1],
            privacy_digest=digest(self.config.privacy.model_dump_json() + str(self.locked)),
        )

    def resume(self, agent: AgentName, role: AttemptRole, tier: int) -> str | None:
        """Resume only an adopted same-scope context with current privacy authorization."""
        self.assert_intact()
        return self.sessions.resume(self.state.task.id, self.identity(agent, role, tier))

    def remember(self, agent: AgentName, role: AttemptRole, tier: int, result: AgentResult) -> None:
        """Persist a successful session binding and record the actual execution identity."""
        identity = self.identity(agent, role, tier)
        context = self.sessions.load(self.state.task.id)
        if (
            result.error_kind != "none"
            or not result.session_id
            or identity is None
            or (context is None or context.brief is None)
            or (self.locked and agent != "local")
        ):
            return
        binding = SessionBinding(
            identity=identity,
            session_id=result.session_id,
            context_digest=context.brief.content_sha256,
            brief_revision=context.brief.revision,
            updated_at=self.state.clock.now(),
        )
        saved = self.sessions.remember(
            self.state.task.id, binding, expected_revision=context.revision
        )
        self.state.record = self.state.record.model_copy(update={"context": saved})

    def begin_call(self, agent: AgentName, role: AttemptRole, tier: int) -> None:
        """Record dispatch identity before the call, including calls interrupted without results."""
        identity = self.identity(agent, role, tier)
        self.executions.append(
            ExecutionIdentity(
                agent=agent,
                role=role,
                tier=tier,
                model_id=identity.model_id if identity else None,
                cli_version=identity.cli_version if identity else None,
            )
        )

    def record(self) -> None:
        """Record all dispatched attempts and packing overhead; never infer live acceptance."""
        state = self.state
        attempts = state.record.attempts
        usages = [
            TokenUsage(
                input_tokens=a.result.tokens_in,
                output_tokens=a.result.tokens_out,
                method="reported",
            )
            if a.result.tokens_in is not None or a.result.tokens_out is not None
            else TokenUsage()
            for a in attempts
        ]
        if len(self.executions) > len(attempts):
            usages.append(TokenUsage())
        fake = any(
            isinstance(self.adapters.get((entry.agent, entry.tier)), FakeAdapter)
            for entry in self.executions
        )
        base = (
            state.handle.base_commit
            if state.handle
            else self.base_commit or state.context.base_commit
        )
        if base is None:
            base = git(state.context.repo_root, "rev-parse", "HEAD", timeout_s=5).stdout.strip()
        self.measurements.put(
            ContextMeasurement(
                experiment_id=self.options.experiment_id or state.task.id,
                sample_id=self.options.sample_id or state.task.id,
                task_id=state.task.id,
                mode=self.options.mode,
                evidence="fake" if fake else self.options.evidence,
                created_at=state.record.created_at,
                repo_hash=digest(str(state.context.repo_root)),
                base_commit=base,
                task_hash=state.record.text_hash,
                configuration_hash=digest(
                    json.dumps(
                        {
                            "config": self.config.model_dump(mode="json"),
                            "options": state.options.model_dump(mode="json"),
                            "task_limits": {
                                "timeout_s": state.task.timeout_s,
                                "max_usd": state.task.max_usd,
                            },
                            "readonly": state.readonly,
                            "review_required": state.record.requires_review,
                        },
                        sort_keys=True,
                    )
                ),
                execution=self.executions,
                provider_usage=combine_usage(usages),
                packing_usage=combine_usage(self.usages),
                completed=state.record.status in (TaskStatus.PASSED, TaskStatus.FAILED)
                and not (state.record.stop_reason or "").startswith(
                    ("cancelled", "deadline_exceeded", "internal_error")
                ),
                passed=state.record.status is TaskStatus.PASSED,
            )
        )
