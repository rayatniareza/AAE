from __future__ import annotations

from typing import Iterable

from aae.agents.registry import AgentRegistry
from aae.models import AgentProfile, AgentStatus, Mission, TeamPlan


def _profiles(agents: Iterable[AgentProfile] | AgentRegistry) -> list[AgentProfile]:
    return agents.list_active() if isinstance(agents, AgentRegistry) else list(agents)


def skill_match(agent: AgentProfile, mission: Mission) -> float:
    total = sum(mission.required_skills.values()) or 1.0
    return sum(weight * agent.skills.get(skill, 0.0) for skill, weight in mission.required_skills.items()) / total


def select_agents(agents: Iterable[AgentProfile] | AgentRegistry, mission: Mission, limit: int = 5) -> list[AgentProfile]:
    eligible = [a for a in _profiles(agents) if a.status == AgentStatus.ACTIVE and "local_compute" in a.permissions]
    return sorted(eligible, key=lambda a: (0.30 * skill_match(a, mission) + 0.25 * a.quality + 0.20 * a.reliability - 0.10 * a.cost / max(mission.budget, 1), a.agent_id), reverse=True)[:limit]


def form_team(agents: Iterable[AgentProfile] | AgentRegistry, mission: Mission, max_agents: int = 5) -> TeamPlan:
    """Greedy weighted set cover, selecting useful marginal skill per unit cost."""
    remaining = dict(mission.required_skills)
    chosen: list[AgentProfile] = []
    cost = 0.0
    profiles = _profiles(agents)
    pool = select_agents(profiles, mission, limit=len(profiles))
    while pool and len(chosen) < max_agents:
        candidates = []
        for agent in pool:
            if cost + agent.cost > mission.budget:
                continue
            gain = sum(mission.required_skills[skill] * min(agent.skills.get(skill, 0), need) for skill, need in remaining.items())
            value = gain * (0.5 + 0.5 * agent.reliability) / max(agent.cost, 0.1)
            candidates.append((value, agent.agent_id, agent, gain))
        if not candidates:
            break
        _, _, best, gain = max(candidates, key=lambda item: (item[0], item[1]))
        if gain <= 0:
            break
        chosen.append(best)
        cost += best.cost
        pool.remove(best)
        for skill in remaining:
            remaining[skill] = max(0.0, remaining[skill] - best.skills.get(skill, 0.0))
    coverage = {skill: min(1.0, sum(a.skills.get(skill, 0.0) for a in chosen) / max(required, 1e-9)) for skill, required in mission.required_skills.items()}
    coverage_score = sum(mission.required_skills[s] * v for s, v in coverage.items()) / max(sum(mission.required_skills.values()), 1e-9)
    score = coverage_score - 0.05 * cost / max(mission.budget, 1)
    return TeamPlan(mission.mission_id, [a.agent_id for a in chosen], coverage, cost, score)
