"""Agent behavior interface, kept independent from scheduling and governance."""
from __future__ import annotations

from abc import ABC, abstractmethod

from aae.models import AgentContext, AgentStatus, AgentTask


class BaseAgent(ABC):
    def __init__(self, agent_id: str, name: str) -> None:
        if not agent_id or not name:
            raise ValueError("agent id and name are required")
        self.agent_id = agent_id
        self.name = name
        self.status = AgentStatus.CREATED

    async def initialize(self, context: AgentContext) -> None:
        """Override to load local resources; no tools are implicitly granted."""

    @abstractmethod
    async def run(self, task: AgentTask, context: AgentContext) -> object:
        """Implement agent-specific work. The runtime owns execution boundaries."""
