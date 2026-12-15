"""Deterministic, weighted team suitability evaluation."""
from __future__ import annotations

from collections import Counter

from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.models import AgentStatus
from .models import TaskRequirements, Team, TeamEvaluation
from .policies import SelfOrganizationPolicy
from .team_builder import capability_level


class TeamEvaluator:
    def __init__(self, registry: AgentRegistry, governance: GovernanceManager,
                 policy: SelfOrganizationPolicy) -> None:
        self.registry, self.governance, self.policy = registry, governance, policy

    def evaluate(self, team: Team, requirements: TaskRequirements) -> TeamEvaluation:
        profiles = []
        conflicts, warnings, missing = [], [], []
        for agent_id in team.agent_ids:
            try:
                profile = self.registry.get(agent_id)
            except KeyError:
                conflicts.append(f"unknown agent: {agent_id}")
                continue
            profiles.append(profile)
            if profile.status != AgentStatus.ACTIVE:
                conflicts.append(f"agent {agent_id} is not active")
            if profile.metadata.get("available", True) is False or profile.metadata.get("availability", "available") != "available":
                conflicts.append(f"agent {agent_id} is unavailable")
            if "local_compute" not in profile.permissions:
                conflicts.append(f"agent {agent_id} lacks local_compute permission")
        if len(set(team.agent_ids)) != len(team.agent_ids):
            conflicts.append("duplicate agent IDs in team")

        skills: dict[str, float] = {}
        for skill, required in requirements.required_skills.items():
            level = max((profile.skills.get(skill, 0.0) for profile in profiles), default=0.0)
            skills[skill] = min(1.0, level / max(required, 1e-9))
            if skills[skill] < 1:
                missing.append(f"skill:{skill}")
        capabilities: dict[str, float] = {}
        for name, required in requirements.required_capabilities.items():
            level = max((capability_level(profile, name) for profile in profiles), default=0.0)
            capabilities[name] = min(1.0, level / max(required, 1e-9))
            if capabilities[name] < 1:
                missing.append(f"capability:{name}")

        permission_hits: dict[str, float] = {}
        for tool in requirements.required_tools:
            permission_hits[f"tool:{tool}"] = float(any(tool in p.tools and f"tool:{tool}" in self.governance.permissions_for(p.agent_id)
                                                        and self.governance.authorize_tool(p, tool) for p in profiles))
            if not permission_hits[f"tool:{tool}"]:
                missing.append(f"tool:{tool}")
        for permission in requirements.required_permissions:
            permission_hits[f"permission:{permission}"] = float(any(permission in self.governance.permissions_for(p.agent_id) for p in profiles))
            if not permission_hits[f"permission:{permission}"]:
                missing.append(f"permission:{permission}")
        permission_score = sum(permission_hits.values()) / len(permission_hits) if permission_hits else float(all(p.status == AgentStatus.ACTIVE for p in profiles))
        skill_score = sum(skills.values()) / len(skills) if skills else 1.0
        capability_score = sum(capabilities.values()) / len(capabilities) if capabilities else 1.0

        roles = [member.assigned_role for member in team.members]
        role_matches = []
        for role in requirements.responsibilities:
            matches = [p for p in profiles if (role.preferred_profile_role and p.role == role.preferred_profile_role)
                       or any(p.skills.get(skill, 0) >= level for skill, level in role.required_skills.items())
                       or any(capability_level(p, cap) >= level for cap, level in role.required_capabilities.items())]
            role_matches.append(float(bool(matches)))
        if requirements.preferred_roles:
            role_matches.append(sum(role in requirements.preferred_roles for role in roles) / len(roles) if roles else 0.0)
        role_score = sum(role_matches) / len(role_matches) if role_matches else 1.0
        unique_roles = len(set(roles))
        composition = min(1.0, unique_roles / max(len(roles), 1))
        minimum_agents = 2 if requirements.complexity >= 4 and len(requirements.required_skills) + len(requirements.required_capabilities) > 1 else 1
        if len(profiles) < minimum_agents:
            composition *= len(profiles) / minimum_agents
            warnings.append(f"task complexity suggests at least {minimum_agents} agents")

        expected_cost = sum(profile.cost for profile in profiles)
        cost_score = max(0.0, min(1.0, 1 - expected_cost / max(requirements.resource_budget, 1e-9)))
        if expected_cost > requirements.resource_budget:
            conflicts.append(f"estimated cost {expected_cost:.3f} exceeds budget {requirements.resource_budget:.3f}")
        efficiency = 1 / (1 + .18 * max(0, len(profiles) - 1) + .04 * requirements.complexity)
        skill_totals = Counter()
        skill_max = Counter()
        for profile in profiles:
            for skill, level in profile.skills.items():
                skill_totals[skill] += level
                skill_max[skill] = max(skill_max[skill], level)
        excess = sum(max(0.0, skill_totals[name] - skill_max[name]) for name in skill_totals)
        total = sum(skill_totals.values())
        redundancy = max(0.0, 1 - excess / total) if total else 1.0
        dimensions = {"capability_coverage": capability_score, "skill_proficiency": skill_score,
                      "role_suitability": role_score, "composition": composition,
                      "permission_compatibility": permission_score, "cost_efficiency": cost_score,
                      "execution_efficiency": efficiency, "redundancy": redundancy}
        weights = self.policy.evaluation_weights
        weight_total = sum(weights.get(key, 0.0) for key in dimensions)
        score = sum(dimensions[key] * weights.get(key, 0.0) for key in dimensions) / max(weight_total, 1e-9)
        rationale = [f"{key}={value:.3f} (weight={weights.get(key, 0.0):.2f})" for key, value in dimensions.items()]
        if not profiles:
            warnings.append("no eligible active agents were assigned")
        if not requirements.required_skills and not requirements.required_capabilities:
            warnings.append("task had no explicit skill or capability requirements")
        return TeamEvaluation(team.team_id, requirements.task_id, score, dimensions, capabilities, skills,
                              expected_cost, efficiency, missing, conflicts, warnings, rationale)
