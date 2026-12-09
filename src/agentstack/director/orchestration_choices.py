"""Pure selection of the next adapter: first choice, lateral fallback, escalation, reviewer.

Every function receives the keys that are usable right now (available, budget- and
privacy-eligible, not yet visited for the role) and only orders them.
"""

from collections.abc import Collection, Mapping, Sequence

from agentstack.contracts import AGENT_NAMES, AgentName, RoutingDecision
from agentstack.director.orchestration_types import Key


def _agent_order(agent: AgentName) -> int:
    return AGENT_NAMES.index(agent)


def _within_tier(tier: int, keys: Collection[Key], ladder: Sequence[AgentName]) -> list[Key]:
    """Keys of one tier: the ladder's agent for that tier first, then the fixed agent order."""
    wanted = ladder[tier - 1] if 1 <= tier <= len(ladder) else None
    return sorted((k for k in keys if k[1] == tier), key=lambda k: (k[0] != wanted, k[0]))


def first_choice(decision: RoutingDecision, usable: Collection[Key]) -> Key | None:
    """The routed (agent, tier), or the same agent's nearest tier at or above it."""
    exact = (decision.agent, decision.tier)
    if exact in usable:
        return exact
    same = sorted(k for k in usable if k[0] == decision.agent and k[1] >= decision.tier)
    return same[0] if same else None


def lateral(
    current: Key,
    usable: Collection[Key],
    lateral_map: Mapping[AgentName, AgentName],
    floor: int,
) -> Key | None:
    """Another provider for the same step: the configured lateral agent, else the same tier."""
    configured = lateral_map.get(current[0])
    options = [
        k
        for k in usable
        if k[0] != current[0]
        and k[1] >= max(floor, 1)
        and (k[0] == configured or k[1] == current[1])
    ]
    options.sort(
        key=lambda k: (k[0] != configured, abs(k[1] - current[1]), k[1], _agent_order(k[0]))
    )
    return options[0] if options else None


def escalate(current_tier: int, usable: Collection[Key], ladder: Sequence[AgentName]) -> Key | None:
    """The first choice in the nearest higher tier that has a usable adapter."""
    for tier in sorted({k[1] for k in usable if k[1] > current_tier}):
        within = _within_tier(tier, usable, ladder)
        if within:
            return within[0]
    return None


def reviewer(
    worker_agent: AgentName,
    usable: Collection[Key],
    lateral_map: Mapping[AgentName, AgentName],
) -> Key | None:
    """A different provider to review: the configured lateral agent, then the strongest tier."""
    configured = lateral_map.get(worker_agent)
    options = [k for k in usable if k[0] != worker_agent and k[1] >= 1]
    options.sort(key=lambda k: (k[0] != configured, -k[1], _agent_order(k[0])))
    return options[0] if options else None
