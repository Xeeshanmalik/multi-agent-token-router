"""The B1 routing service: L1 deterministic rules, then the L2 classifier (§5.5-5.6).

`Router` has no durable side effects: it creates no files, reservations or telemetry and never
starts a server. Its only I/O is reading the repository for privacy checks and at most one
local classifier call through the supplied (shared, FIFO-admitted) `LocalClient`.
"""

import time
from collections.abc import Sequence

from agentstack.config import Config
from agentstack.contracts import (
    AgentName,
    CategorySample,
    DecisionLayer,
    RouteHint,
    RouteUnavailableError,
    RoutingContext,
    RoutingDecision,
    RunOptions,
    TaskSpec,
)
from agentstack.director import routing_keywords as kw
from agentstack.director import routing_tiers as tiers
from agentstack.director.classifier import Classification, classify
from agentstack.director.rules import RuleOutcome, evaluate
from agentstack.llm.local_client import LocalClient


class Router:
    """Concrete `RoutingService`: privacy-first eligibility, then one permitted initial route."""

    def __init__(self, config: Config, client: LocalClient | None) -> None:
        self._config = config
        self._client = client

    def guard(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
    ) -> RouteHint:
        """Narrow eligibility, enforcing privacy before forced choices or classification."""
        return evaluate(task.text, context, options, eligible, self._config).hint

    def route(
        self,
        task: TaskSpec,
        context: RoutingContext,
        options: RunOptions,
        eligible: Sequence[AgentName],
        history: Sequence[CategorySample],
    ) -> RoutingDecision:
        """Choose one permitted initial route or raise RouteUnavailableError."""
        outcome = evaluate(task.text, context, options, eligible, self._config)
        hint = outcome.hint
        if not hint.allowed:
            raise RouteUnavailableError("; ".join(hint.reasons) or "no eligible agent")
        if outcome.tier0 and "local" in hint.allowed:
            return self._decision(task, hint, "local", 0, layer="policy", readonly=True)
        classification = classify(
            self._client,
            task.text,
            context,
            tier1_hint=outcome.tier1_hint,
            deadline=self._deadline(task, context),
        )
        return self._classified(task, context, outcome, classification, history)

    def _classified(
        self,
        task: TaskSpec,
        context: RoutingContext,
        outcome: RuleOutcome,
        classification: Classification,
        history: Sequence[CategorySample],
    ) -> RoutingDecision:
        hint = outcome.hint
        output = classification.output
        notes = [classification.note]
        fanout = output.complexity == 5
        if fanout:
            notes.append("complexity 5: fan-out planner required (M7); not dispatched")
        if hint.forced is not None:
            tier = tiers.agent_tier(hint.forced, self._config.routing)
            return self._decision(
                task,
                hint,
                hint.forced,
                tier,
                "forced",
                hint.readonly,
                classification,
                notes,
                fanout,
            )
        if outcome.prefer_google and "google" in hint.allowed:
            return self._decision(
                task, hint, "google", 2, "policy", hint.readonly, classification, notes, fanout
            )
        if outcome.prefer_google:
            notes.append("Google agent preferred but not eligible")
        routing = self._config.routing
        sensitive = bool(kw.SENSITIVE_CODE.search(" ".join([task.text, *context.paths])))
        bumps = tiers.bump_reasons(output, sensitive)
        floor = tiers.category_floor_reason(output.task_type, history, routing.category_floor)
        if bumps:
            notes.append(f"one-tier bump: {', '.join(bumps)}")
        if floor is not None:
            notes.append(floor)
        target = tiers.target_tier(output, bumped=bool(bumps), floor_bumped=floor is not None)
        google_first = output.multimodal or output.context_tokens > routing.long_context_tokens
        agent, tier, choice_notes = tiers.choose_agent(
            target, hint.allowed, routing, google_first=google_first
        )
        notes.append(f"complexity {output.complexity} -> tier {target}")
        notes += choice_notes
        return self._decision(
            task,
            hint,
            agent,
            tier,
            classification.layer,
            hint.readonly or tier == 0,
            classification,
            notes,
            fanout,
        )

    def _deadline(self, task: TaskSpec, context: RoutingContext) -> float:
        task_deadline = time.monotonic() + task.timeout_s
        return task_deadline if context.deadline is None else min(context.deadline, task_deadline)

    def _decision(
        self,
        task: TaskSpec,
        hint: RouteHint,
        agent: AgentName,
        tier: int,
        layer: DecisionLayer,
        readonly: bool,
        classification: Classification | None = None,
        notes: Sequence[str] = (),
        fanout: bool = False,
    ) -> RoutingDecision:
        return RoutingDecision(
            task_id=task.id,
            layer=layer,
            agent=agent,
            tier=tier,
            readonly=readonly,
            fanout=fanout,
            candidates=list(hint.allowed),
            reasons=[*hint.reasons, *notes],
            classifier=None if classification is None else classification.output,
        )
