"""Registry and governance adapter for TESTING candidates and approved agents."""
from __future__ import annotations

from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.models import AgentProfile, AgentStatus


class AgentProvisioner:
    def __init__(self, registry: AgentRegistry, governance: GovernanceManager) -> None:
        self.registry = registry
        self.governance = governance

    def provision_candidate(self, profile: AgentProfile) -> AgentProfile:
        if profile.status != AgentStatus.TESTING:
            raise ValueError("new factory candidates must enter TESTING status")
        registered = self.registry.register(profile, actor="agent_factory")
        self.governance.register_profile(registered)
        return registered

    def activate_approved(self, candidate_id: str, approver_id: str) -> AgentProfile:
        profile = self.registry.get(candidate_id)
        if profile.status != AgentStatus.TESTING:
            raise ValueError("only a testing candidate can be activated")
        return self.registry.activate(candidate_id, actor=approver_id, validation_approved=True)

    def archive(self, candidate_id: str, actor: str, reason: str) -> AgentProfile:
        return self.registry.archive(candidate_id, actor=actor, reason=reason)
