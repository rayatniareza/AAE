"""Rechecks governance and registry eligibility immediately before runtime dispatch."""
from __future__ import annotations
from aae.models import AgentContext, AgentStatus, AgentTask
from .exceptions import TeamNotReadyError

class AgentDispatcher:
    def __init__(self, runtime, registry, governance, agents, factory=None):
        self.runtime, self.registry, self.governance = runtime, registry, governance
        self.agents, self.factory = agents, factory

    def resolve(self, agent_id):
        if agent_id in self.agents: return self.agents[agent_id]
        if self.factory is not None: return self.factory.get_runtime_agent(agent_id)
        raise KeyError(f"no runtime implementation is configured for agent {agent_id}")

    async def dispatch(self, assignment, task, *, required_permissions=(), metadata=None):
        profile = self.registry.get(assignment.agent_id)
        if profile.status != AgentStatus.ACTIVE or "local_compute" not in profile.permissions:
            raise PermissionError(f"agent is no longer eligible: {assignment.agent_id}")
        missing = set(required_permissions) - set(self.governance.permissions_for(profile.agent_id))
        if missing: raise PermissionError(f"required permission revoked before dispatch: {sorted(missing)}")
        for permission in required_permissions:
            if permission.startswith("tool:"):
                self.governance.require_tool(profile, permission.removeprefix("tool:"))
        agent = self.resolve(assignment.agent_id)
        context = AgentContext(run_id=task.task_id, agent_id=profile.agent_id,
            permissions=self.governance.permissions_for(profile.agent_id), cost_per_second=profile.cost,
            metadata={"orchestration": True, **(metadata or {})})
        return await self.runtime.execute(agent, task, context)
