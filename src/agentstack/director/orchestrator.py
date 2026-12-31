"""The Director: plan a route without side effects, or run a task through its lifecycle."""

import contextlib
import hashlib
import sys
from collections.abc import Callable, Mapping
from datetime import datetime

from agentstack.config import Config
from agentstack.contracts import (
    Adapter,
    AdaptiveObservation,
    AgentName,
    BudgetService,
    ContextRunOptions,
    RouteHint,
    RouteUnavailableError,
    RoutingContext,
    RoutingDecision,
    RoutingService,
    RunOptions,
    TaskRecord,
    TaskSpec,
    TaskStatus,
    TaskStore,
    TelemetryStore,
    Verifier,
    WorkspaceManager,
)
from agentstack.director.adaptive_runtime import AdaptiveLifecycle
from agentstack.director.budget import BudgetGuard
from agentstack.director.context_flow import TaskContextFlow
from agentstack.director.dispatcher import Dispatcher
from agentstack.director.orchestration_eligibility import Eligibility, Verdict
from agentstack.director.orchestration_ladder import Ladder
from agentstack.director.orchestration_state import RunState
from agentstack.director.orchestration_types import Clock


class NoEligibleRouteError(RouteUnavailableError):
    """No permitted route; `stop_reason` is the machine-prefixed reason recorded on the task."""

    def __init__(self, stop_reason: str) -> None:
        super().__init__(stop_reason)
        self.stop_reason = stop_reason


class Director:
    """Routes a task, dispatches workers through the ladder and reviews high-risk results.

    Every dependency is injected; nothing is constructed or probed by the constructor.
    """

    def __init__(
        self,
        *,
        config: Config,
        router: RoutingService,
        budget: BudgetService,
        workspaces: WorkspaceManager,
        tasks: TaskStore,
        verifier: Verifier,
        telemetry: TelemetryStore,
        adapters: Mapping[tuple[AgentName, int], Adapter],
        confirm_paid: Callable[[AgentName, float], bool],
        summarize: Callable[[str, int, float | None], str],
        monotonic: Callable[[], float],
        now: Callable[[], datetime],
        context_factory: Callable[[RunState, ContextRunOptions], TaskContextFlow] | None = None,
        progress: Callable[[TaskRecord], None] | None = None,
        adaptive: AdaptiveLifecycle | None = None,
    ) -> None:
        self._config = config
        self._router = router
        self._budget = budget
        self._workspaces = workspaces
        self._tasks = tasks
        self._verifier = verifier
        self._telemetry = telemetry
        self._adapters = adapters
        self._confirm_paid = confirm_paid
        self._summarize = summarize
        self._monotonic = monotonic
        self._now = now
        self._context_factory = context_factory
        self._progress = progress
        self._adaptive = adaptive

    def plan(self, task: TaskSpec, context: RoutingContext, options: RunOptions) -> RoutingDecision:
        """Return the routing decision with no worktree, reservation, note, state or telemetry."""
        clock = self._clock(task, context)
        decision, _, _, _ = self._route(
            task,
            self._with_deadline(context, clock),
            options,
            self._cap(task, options),
            self._eligibility(clock),
        )
        return decision

    def run(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        *,
        context_options: ContextRunOptions | None = None,
    ) -> TaskRecord:
        """Run `task` to a terminal state and return its persisted record.

        A cancellation (KeyboardInterrupt) is persisted as a stopped task and re-raised.
        """
        clock = self._clock(task, context)
        context = self._with_deadline(context, clock)
        cap = self._cap(task, options)
        created = self._now()
        record = TaskRecord(
            id=task.id,
            repo_root=context.repo_root,
            created_at=created,
            updated_at=created,
            text_hash=hashlib.sha256(task.text.encode("utf-8")).hexdigest(),
            max_usd=cap,
        )
        if options.dry_run:
            return self._dry_run(task, context, options, cap, record)
        state = RunState(
            task=task,
            context=context,
            options=options,
            cap=cap,
            clock=clock,
            record=record,
            tasks=self._tasks,
            telemetry=self._telemetry,
            progress=self._progress,
        )
        if self._context_factory is not None:
            state.context_flow = self._context_factory(
                state, context_options or ContextRunOptions()
            )
        self._tasks.put(record)
        self._telemetry.begin(task, record)
        try:
            return self._execute(state)
        except (KeyboardInterrupt, SystemExit):
            state.finish(TaskStatus.FAILED, "cancelled: the run was interrupted")
            raise
        except Exception as exc:
            state.finish(TaskStatus.FAILED, f"internal_error: {type(exc).__name__}")
            raise
        finally:
            if state.context_flow is not None:
                if sys.exception() is not None:
                    # A secondary telemetry failure must not replace cancellation or
                    # the original execution failure. Normal completion surfaces errors.
                    with contextlib.suppress(Exception):
                        state.context_flow.record()
                else:
                    state.context_flow.record()
            if self._adaptive is not None:
                if sys.exception() is not None:
                    with contextlib.suppress(Exception):
                        self._adaptive.finish(state.record)
                else:
                    self._adaptive.finish(state.record)

    def record_fanout(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        decision: RoutingDecision,
    ) -> TaskRecord:
        """Persist an already-planned M7 stop without reclassifying, authorizing or dispatching."""
        if not decision.fanout or decision.task_id != task.id:
            raise ValueError("a matching fan-out decision is required")
        moment = self._now()
        record = TaskRecord(
            id=task.id,
            repo_root=context.repo_root,
            status=TaskStatus.FAILED,
            created_at=moment,
            updated_at=moment,
            text_hash=hashlib.sha256(task.text.encode("utf-8")).hexdigest(),
            max_usd=self._cap(task, options),
            decision=decision,
            summary="complexity-5 fan-out is built in M7",
            stop_reason="fanout_requires_m7",
        )
        self._tasks.put(record)
        self._telemetry.begin(task, record)
        self._telemetry.record_decision(decision)
        self._telemetry.finish(record)
        return record

    def _dry_run(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        cap: float,
        record: TaskRecord,
    ) -> TaskRecord:
        try:
            decision, _, _, _ = self._route(
                task, context, options, cap, self._eligibility(self._clock(task, context))
            )
        except NoEligibleRouteError as exc:
            return record.model_copy(update={"stop_reason": exc.stop_reason})
        return record.model_copy(update={"decision": decision, "stop_reason": "dry_run"})

    def _execute(self, state: RunState) -> TaskRecord:
        if state.clock.expired():
            return state.finish(TaskStatus.FAILED, "deadline_exceeded: task deadline reached")
        if state.context_flow is not None:
            state.context_flow.initialize()
        eligibility = self._eligibility(state.clock)
        state.set_status(TaskStatus.ROUTING)
        try:
            decision, hint, verdict, observation = self._route(
                state.task, state.context, state.options, state.cap, eligibility
            )
        except NoEligibleRouteError as exc:
            return state.finish(TaskStatus.FAILED, exc.stop_reason)
        state.readonly = state.options.readonly or hint.readonly or decision.readonly
        state.update(decision=decision, requires_review=self._needs_review(decision))
        self._telemetry.record_decision(decision)
        if self._adaptive is not None and observation is not None:
            self._adaptive.observe(observation)
        if decision.fanout:
            return state.finish(
                TaskStatus.FAILED, "fanout_requires_m7", "complexity-5 fan-out is built in M7"
            )
        ladder = Ladder(
            config=self._config,
            eligibility=eligibility,
            dispatcher=Dispatcher(
                config=self._config,
                budget=self._budget,
                adapters=self._adapters,
                confirm_paid=self._confirm_paid,
            ),
            workspaces=self._workspaces,
            verifier=self._verifier,
            telemetry=self._telemetry,
            summarize=self._summarize,
        )
        return ladder.run(state, decision, verdict, hint.min_tier)

    def _route(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        cap: float,
        eligibility: Eligibility,
    ) -> tuple[RoutingDecision, RouteHint, Verdict, AdaptiveObservation | None]:
        started = self._monotonic()
        verdict = eligibility.check(task, context, options, cap)
        if context.deadline is not None and self._monotonic() >= context.deadline:
            raise NoEligibleRouteError(
                "deadline_exceeded: task deadline reached during eligibility"
            )
        if verdict.hint is None or not verdict.allowed:
            raise NoEligibleRouteError(verdict.stop_reason())
        hint = verdict.hint
        routed = options.model_copy(update={"readonly": True}) if hint.readonly else options
        window = self._config.routing.category_floor.window
        try:
            decision = self._router.route(
                task,
                context,
                routed,
                verdict.allowed,
                self._telemetry.category_history(None, window),
            )
        except RouteUnavailableError as exc:
            raise NoEligibleRouteError(f"no_eligible_route: {exc}") from exc
        if decision.agent not in verdict.allowed:
            raise NoEligibleRouteError(
                "no_eligible_route: the router chose an agent that is not eligible"
            )
        if decision.tier < hint.min_tier:
            decision = decision.model_copy(
                update={
                    "tier": hint.min_tier,
                    "reasons": [*decision.reasons, f"raised to tier {hint.min_tier} by policy"],
                }
            )
        observation = None
        if self._adaptive is not None:
            keys = eligibility.available_keys()
            headroom = (
                self._budget.headroom(task.id, verdict.allowed, cap)
                if isinstance(self._budget, BudgetGuard)
                else None
            )
            decision, observation = self._adaptive.choose(
                decision,
                keys,
                verdict.allowed,
                headroom,
                created_at=self._now(),
                duration_s=max(self._monotonic() - started, 0.0),
            )
            observation = observation.model_copy(
                update={"routing_duration_s": max(self._monotonic() - started, 0.0)}
            )
        if context.deadline is not None and self._monotonic() >= context.deadline:
            raise NoEligibleRouteError("deadline_exceeded: task deadline reached during routing")
        return decision, hint, verdict, observation

    def _needs_review(self, decision: RoutingDecision) -> bool:
        risk = decision.classifier.risk if decision.classifier else None
        return self._config.routing.high_risk_review and risk == "high"

    def _eligibility(self, clock: Clock) -> Eligibility:
        return Eligibility(
            router=self._router, budget=self._budget, adapters=self._adapters, clock=clock
        )

    def _clock(self, task: TaskSpec, context: RoutingContext) -> Clock:
        deadline = self._monotonic() + task.timeout_s
        if context.deadline is not None:
            deadline = min(deadline, context.deadline)
        return Clock(self._monotonic, self._now, deadline)

    @staticmethod
    def _with_deadline(context: RoutingContext, clock: Clock) -> RoutingContext:
        return context.model_copy(update={"deadline": clock.deadline})

    def _cap(self, task: TaskSpec, options: RunOptions) -> float:
        """The effective per-task USD cap: the minimum of config, task and run overrides."""
        limits = [self._config.budgets.per_task_usd_max, task.max_usd, options.max_usd]
        return min(v for v in limits if v is not None)
