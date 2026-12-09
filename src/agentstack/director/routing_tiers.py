"""Tier arithmetic and agent choice for the router (§5.6; B1 private helper).

Complexity 1/2/3/4 maps to tiers 0/1/2/3 and 5 to tier 3 with fan-out. One combined bump for
high risk, confidence < 0.5 or sensitive code, then at most one category-floor bump; both
saturate at tier 3. Agents come only from `allowed`; an excluded agent is never reintroduced.
"""

from collections.abc import Sequence

from agentstack.config import CategoryFloor, Routing
from agentstack.contracts import AgentName, CategorySample, ClassifierOutput, RouteUnavailableError

MAX_TIER = 3
LOW_CONFIDENCE = 0.5
_COMPLEXITY_TIER = {1: 0, 2: 1, 3: 2, 4: 3, 5: 3}


def base_tier(complexity: int) -> int:
    """Map classifier complexity (1-5) to a starting tier (0-3)."""
    return _COMPLEXITY_TIER[complexity]


def bump_reasons(output: ClassifierOutput, sensitive_code: bool) -> list[str]:
    """Return why the combined one-tier bump applies; empty if it does not."""
    reasons: list[str] = []
    if output.risk == "high":
        reasons.append("risk=high")
    if output.confidence < LOW_CONFIDENCE:
        reasons.append(f"confidence {output.confidence:.2f} < {LOW_CONFIDENCE}")
    if sensitive_code:
        reasons.append("security/auth/concurrency/migration code")
    return reasons


def category_floor_reason(
    task_type: str, history: Sequence[CategorySample], floor: CategoryFloor
) -> str | None:
    """Return why the category floor bumps this task type, or None.

    Uses the newest `floor.window` starting outcomes of the same type, one per task, and bumps
    only when the failure rate is strictly greater than `floor.fail_rate`.
    """
    same_type = [s for s in history if s.task_type == task_type]
    newest_first = sorted(same_type, key=lambda s: s.created_at, reverse=True)
    window: dict[str, CategorySample] = {}
    for sample in newest_first:
        if len(window) == floor.window:
            break
        window.setdefault(sample.task_id, sample)
    if not window:
        return None
    failures = sum(not s.passed for s in window.values())
    if failures / len(window) <= floor.fail_rate:
        return None
    return (
        f"category floor: {task_type} failed at its starting tier in {failures}/{len(window)} "
        f"recent tasks (> {floor.fail_rate:.0%})"
    )


def target_tier(output: ClassifierOutput, *, bumped: bool, floor_bumped: bool) -> int:
    """Apply the bumps to the base tier, saturating at `MAX_TIER`."""
    tier = base_tier(output.complexity)
    for applies in (bumped, floor_bumped):
        if applies:
            tier = min(tier + 1, MAX_TIER)
    return tier


def agent_tier(agent: AgentName, routing: Routing) -> int:
    """The worker tier an agent naturally serves: its ladder rung, or 2 for Google."""
    if agent in routing.ladder:
        return min(routing.ladder.index(agent) + 1, MAX_TIER)
    return 2 if agent == "google" else 1


def _ladder_agent(tier: int, routing: Routing) -> AgentName:
    return routing.ladder[min(tier - 1, len(routing.ladder) - 1)]


def _agents_at(tier: int, routing: Routing, google_first: bool) -> list[AgentName]:
    if tier == 0:
        return ["local"]
    primary = _ladder_agent(tier, routing)
    options: list[AgentName] = [primary]
    lateral = routing.lateral.get(primary)
    if lateral is not None:
        options.append(lateral)
    if tier == 2 and google_first:
        options.insert(0, "google")
    elif tier == 2:
        options.append("google")
    unique = list(dict.fromkeys(options))
    return [a for a in unique if agent_tier(a, routing) == tier]


def choose_agent(
    tier: int, allowed: Sequence[AgentName], routing: Routing, *, google_first: bool
) -> tuple[AgentName, int, list[str]]:
    """Pick an allowed agent at `tier`, else the nearest tier above, else below.

    Walking down never lands on tier 0 (a local answer) unless tier 0 was the target.
    Raises RouteUnavailableError if no allowed agent serves any tier.
    """
    upward = list(range(tier, MAX_TIER + 1))
    downward = list(range(tier - 1, 0 if tier > 0 else -1, -1))
    for candidate_tier in upward + downward:
        for agent in _agents_at(candidate_tier, routing, google_first):
            if agent in allowed:
                notes = []
                if candidate_tier != tier:
                    notes.append(
                        f"no eligible agent at tier {tier}; using {agent} at tier {candidate_tier}"
                    )
                return agent, candidate_tier, notes
    raise RouteUnavailableError(f"no eligible agent serves any tier (allowed: {list(allowed)})")
