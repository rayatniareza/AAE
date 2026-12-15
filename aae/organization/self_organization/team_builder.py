"""Capability-driven composition using the existing registry and selector."""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.models import AgentProfile, AgentStatus, Mission
from aae.organization import selector
from .models import FormationConstraints, TaskRequirements, TeamMember, TeamRole
from .policies import SelfOrganizationPolicy


def capability_level(profile: AgentProfile, name: str) -> float:
    levels = {capability.name: capability.proficiency for capability in profile.capabilities}
    return max(levels.get(name, 0.0), profile.skills.get(name, 0.0))


def historical_quality(profile: AgentProfile) -> float:
    scores = [float(item["score"]) for item in profile.evaluation_history
              if isinstance(item, dict) and isinstance(item.get("score"), (int, float)) and 0 <= item["score"] <= 1]
    return sum(scores) / len(scores) if scores else profile.quality


class TeamBuilder:
    def __init__(self, registry: AgentRegistry, governance: GovernanceManager,
                 policy: SelfOrganizationPolicy) -> None:
        self.registry, self.governance, self.policy = registry, governance, policy

    def compose(self, requirements: TaskRequirements, constraints: FormationConstraints | None = None,
                *, allowed_agent_ids: Iterable[str] | None = None) -> tuple[list[TeamMember], dict[str, float], float, list[TeamRole], list[str]]:
        constraints = constraints or FormationConstraints()
        max_size = min(constraints.max_team_size or requirements.maximum_team_size or self.policy.max_team_size,
                       requirements.maximum_team_size or self.policy.max_team_size, self.policy.max_team_size)
        max_cost = constraints.max_cost if constraints.max_cost is not None else requirements.resource_budget
        max_cost = min(max_cost, self.policy.max_cost)
        mission_skills = dict(requirements.required_skills)
        for capability, level in requirements.required_capabilities.items():
            mission_skills.setdefault(capability, level)
        mission = Mission(requirements.task_id, requirements.description, mission_skills, budget=max_cost)
        profiles = self.registry.list_active()
        profiles = [profile for profile in profiles
                    if profile.metadata.get("available", True) is not False
                    and profile.metadata.get("availability", "available") == "available"
                    and "local_compute" in profile.permissions]
        if allowed_agent_ids is not None:
            allowed = set(allowed_agent_ids)
            profiles = [profile for profile in profiles if profile.agent_id in allowed]
        max_candidates = min(constraints.max_candidates or self.policy.max_candidates, self.policy.max_candidates)
        # Selector keeps its existing ranking and eligibility contract; this layer adds capability,
        # history, cost, and permission-aware marginal coverage.
        candidates = selector.select_agents(profiles, mission, limit=max_candidates)
        required_items = [("skill", name, level) for name, level in requirements.required_skills.items()]
        required_items.extend(("capability", name, level) for name, level in requirements.required_capabilities.items())
        required_items.extend(("tool", name, 1.0) for name in requirements.required_tools)
        required_items.extend(("permission", name, 1.0) for name in requirements.required_permissions)
        covered: dict[str, float] = {f"{kind}:{name}": 0.0 for kind, name, _ in required_items}
        selected: list[AgentProfile] = []
        rationale: list[str] = []
        cost = 0.0
        while candidates and len(selected) < max_size:
            options = []
            for profile in candidates:
                if cost + profile.cost > max_cost:
                    continue
                gain = 0.0
                contributions: dict[str, float] = {}
                for kind, name, target in required_items:
                    key = f"{kind}:{name}"
                    if kind == "skill":
                        level = profile.skills.get(name, 0.0)
                    elif kind == "capability":
                        level = capability_level(profile, name)
                    elif kind == "tool":
                        explicitly_allowed = (name in profile.tools and f"tool:{name}" in self.governance.permissions_for(profile.agent_id))
                        level = float(self.governance.authorize_tool(profile, name)) if explicitly_allowed else 0.0
                    else:
                        level = float(name in self.governance.permissions_for(profile.agent_id))
                    after = min(1.0, max(covered[key], min(1.0, level / max(target, 1e-9))))
                    marginal = after - covered[key]
                    gain += marginal / max(len(required_items), 1)
                    if marginal > 0:
                        contributions[key] = level
                role_bonus = .01 if profile.role in requirements.preferred_roles else 0.0
                quality = .5 * profile.reliability + .5 * historical_quality(profile)
                utility = (gain * (.5 + .5 * quality) + role_bonus) / (1 + self.policy.cost_penalty * profile.cost / max(max_cost, .01))
                options.append((utility, profile.agent_id, profile, contributions, gain))
            if not options:
                break
            _, _, best, contributions, gain = max(options, key=lambda item: (item[0], item[1]))
            if gain <= 0 and required_items:
                break
            if not required_items and not selected:
                best = max(candidates, key=lambda profile: (historical_quality(profile), profile.reliability, profile.agent_id))
                contributions = {}
            selected.append(best)
            candidates.remove(best)
            cost += best.cost
            for key, level in contributions.items():
                kind, name = key.split(":", 1)
                target = next(value for item_kind, item_name, value in required_items if item_kind == kind and item_name == name)
                ratio = min(1.0, level / max(target, 1e-9)) if kind in ("skill", "capability") else 1.0
                covered[key] = max(covered[key], ratio)
            if contributions:
                reason = ", ".join(f"{key} ({value:.2f})" for key, value in sorted(contributions.items()))
            else:
                reason = "best available profile for an unstructured task"
            rationale.append(f"{best.name} ({best.agent_id}) selected for {reason}; reliability={best.reliability:.2f}, historical_quality={historical_quality(best):.2f}, cost={best.cost:.2f}.")
            if not required_items:
                break
            if required_items and all(covered[key] >= 1.0 for key in covered):
                break

        members, roles = self._assign_responsibilities(selected, requirements)
        coverage = self._coverage(selected, requirements)
        return members, coverage, cost, roles, rationale

    def _coverage(self, profiles: list[AgentProfile], requirements: TaskRequirements) -> dict[str, float]:
        result: dict[str, float] = {}
        for skill, target in requirements.required_skills.items():
            result[f"skill:{skill}"] = min(1.0, max((p.skills.get(skill, 0.0) for p in profiles), default=0.0) / max(target, 1e-9))
        for capability, target in requirements.required_capabilities.items():
            result[f"capability:{capability}"] = min(1.0, max((capability_level(p, capability) for p in profiles), default=0.0) / max(target, 1e-9))
        for tool in requirements.required_tools:
            result[f"tool:{tool}"] = float(any(tool in p.tools and f"tool:{tool}" in self.governance.permissions_for(p.agent_id)
                                              and self.governance.authorize_tool(p, tool) for p in profiles))
        for permission in requirements.required_permissions:
            result[f"permission:{permission}"] = float(any(permission in self.governance.permissions_for(p.agent_id) for p in profiles))
        return result

    def _assign_responsibilities(self, profiles: list[AgentProfile], requirements: TaskRequirements) -> tuple[list[TeamMember], list[TeamRole]]:
        assigned: dict[str, list[str]] = defaultdict(list)
        role_defs = list(requirements.responsibilities)
        for skill in requirements.required_skills:
            role_defs.append(TeamRole(skill, (f"deliver {skill} capability",), required_skills={skill: requirements.required_skills[skill]}))
        for capability in requirements.required_capabilities:
            role_defs.append(TeamRole(capability, (f"deliver {capability} capability",), required_capabilities={capability: requirements.required_capabilities[capability]}))
        for role in role_defs:
            def fit(profile: AgentProfile) -> tuple[float, int, str]:
                score = sum(profile.skills.get(k, 0.0) / max(v, .01) for k, v in role.required_skills.items())
                score += sum(capability_level(profile, k) / max(v, .01) for k, v in role.required_capabilities.items())
                if role.preferred_profile_role and profile.role == role.preferred_profile_role:
                    score += 1.0
                return score, int(profile.role in requirements.preferred_roles), profile.agent_id
            if profiles:
                winner = max(profiles, key=fit)
                assigned[winner.agent_id].extend(role.responsibilities or (role.name,))
        members = []
        for profile in profiles:
            contribution = {skill: value for skill, value in profile.skills.items() if skill in requirements.required_skills}
            members.append(TeamMember(profile.agent_id, profile.role, sorted(set(assigned[profile.agent_id])),
                                      contribution, ""))
        return members, role_defs

    def profiles_for(self, members: Iterable[TeamMember]) -> list[AgentProfile]:
        profiles = []
        for member in members:
            try:
                profiles.append(self.registry.get(member.agent_id))
            except KeyError:
                continue
        return profiles
