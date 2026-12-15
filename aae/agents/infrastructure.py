"""Composition root for the local AAE runtime and five foundational roles."""
from __future__ import annotations

from dataclasses import dataclass

from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.agents.roles import DemonstrationAgent, FOUNDATIONAL_PROFILES
from aae.agents.runtime.executor import AgentRuntime
from aae.models import AgentCapability, AgentProfile, AgentStatus


@dataclass
class AAEInfrastructure:
    registry: AgentRegistry
    governance: GovernanceManager
    runtime: AgentRuntime
    agents: dict[str, DemonstrationAgent]


def build_infrastructure() -> AAEInfrastructure:
    registry = AgentRegistry()
    governance = GovernanceManager(registry)
    agents: dict[str, DemonstrationAgent] = {}
    for agent_id, name, role, skills in FOUNDATIONAL_PROFILES:
        profile = AgentProfile(agent_id=agent_id, name=name, role=role, skills=skills,
                               quality=.75, reliability=.90, cost=.1,
                               permissions=frozenset({"local_compute"}), status=AgentStatus.ACTIVE,
                               description=f"Foundational deterministic demo profile for the {role} role.",
                               capabilities=tuple(AgentCapability(skill, value) for skill, value in skills.items()),
                               origin="aae.bootstrap", metadata={"implementation": "deterministic_mock"})
        registry.register(profile, actor="aae.bootstrap")
        governance.register_profile(profile)
        agents[agent_id] = DemonstrationAgent(agent_id, name)
    return AAEInfrastructure(registry, governance, AgentRuntime(registry, governance), agents)
