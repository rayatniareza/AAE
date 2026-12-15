from __future__ import annotations

from dataclasses import dataclass

from aae.models import AgentProfile, Mission, TeamPlan
from aae.organization.selector import form_team


@dataclass
class ReorganizationDecision:
    action: str
    reason: str
    health: float
    proposed_team: TeamPlan | None = None


def team_health(score: float, reliability: float, coverage: float, coordination_cost: float, overlap: float) -> float:
    return 0.30 * score + 0.20 * reliability + 0.25 * coverage - 0.15 * coordination_cost - 0.10 * overlap


def propose_reorganization(current_ids: list[str], agents: list[AgentProfile], mission: Mission, observed_score: float, dwell_steps: int, threshold: float = 0.50, min_dwell: int = 2) -> ReorganizationDecision:
    current = [a for a in agents if a.agent_id in current_ids]
    cov = sum(min(1.0, sum(a.skills.get(s, 0) for a in current) / max(w, 1e-9)) * w for s, w in mission.required_skills.items()) / max(sum(mission.required_skills.values()), 1e-9)
    reliability = sum(a.reliability for a in current) / max(len(current), 1)
    cost_ratio = sum(a.cost for a in current) / max(mission.budget, 1)
    health = team_health(observed_score, reliability, cov, cost_ratio, 0.0)
    if dwell_steps < min_dwell:
        return ReorganizationDecision("keep_team", "minimum_dwell_time", health)
    if health >= threshold:
        return ReorganizationDecision("keep_team", "health_above_threshold", health)
    plan = form_team(agents, mission)
    if set(plan.agent_ids) == set(current_ids):
        return ReorganizationDecision("keep_team", "no_better_team_available", health)
    return ReorganizationDecision("propose_reorganization", "team_health_below_threshold", health, plan)
