"""Extensible, non-executing builder interface and deterministic mock builder."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from aae.agents.runtime.base import BaseAgent
from aae.models import AgentCapability, AgentContext, AgentProfile, AgentStatus, AgentTask
from .models import AgentCreationRequest
from .templates import AgentTemplate


@dataclass
class BuiltCandidate:
    profile: AgentProfile
    runtime_agent: BaseAgent
    template: AgentTemplate


class AgentBuilder(ABC):
    @abstractmethod
    def build(self, request: AgentCreationRequest, template: AgentTemplate, candidate_id: str) -> BuiltCandidate:
        """Produce a profile and safe runtime implementation without executing generated code."""


class ConfigurationDrivenAgent(BaseAgent):
    """Generic configured mock implementation. It does not interpret code or run tools."""
    def __init__(self, agent_id: str, name: str, template_id: str, config: dict[str, Any]) -> None:
        super().__init__(agent_id, name)
        self.template_id = template_id
        self.config = dict(config)

    async def run(self, task: AgentTask, context: AgentContext) -> dict[str, Any]:
        input_keys = sorted(task.input)
        limit = self.config.get("max_output_items")
        if isinstance(limit, int) and limit >= 0:
            input_keys = input_keys[:limit]
        return {"task_id": task.task_id, "status": "ok", "template_id": self.template_id,
                "input_keys": input_keys, "label": self.config.get("output_label", self.template_id),
                "mode": "deterministic_mock"}


class ConfigurationDrivenBuilder(AgentBuilder):
    def build(self, request: AgentCreationRequest, template: AgentTemplate, candidate_id: str) -> BuiltCandidate:
        config = {**template.default_config, **request.runtime_config}
        capability_names = dict.fromkeys((*template.expected_capabilities, *request.required_capabilities))
        capabilities = tuple(AgentCapability(name, request.required_skills.get(name, .7))
                             for name in capability_names)
        profile = AgentProfile(
            agent_id=candidate_id, name=request.name, role=request.role, description=request.description,
            skills=dict(request.required_skills), quality=.5, reliability=.75, cost=.1,
            permissions=frozenset(set(template.default_permissions) | set(request.requested_permissions)),
            status=AgentStatus.TESTING, version=request.version, version_history=[request.version],
            capabilities=capabilities, tools=tuple(request.permitted_tools), origin=f"factory:{request.originating_agent_id or 'system'}",
            metadata={"creation_reason": request.creation_reason, "request_id": request.request_id,
                      "template_id": template.template_id, "runtime_config": config,
                      "originating_agent_id": request.originating_agent_id,
                      "implementation": "configuration_driven_mock"})
        runtime_agent = ConfigurationDrivenAgent(candidate_id, request.name, template.template_id, config)
        return BuiltCandidate(profile, runtime_agent, template)
