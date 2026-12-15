"""Deterministic mock role agents used by the local infrastructure demo."""
from __future__ import annotations

from aae.agents.runtime.base import BaseAgent
from aae.models import AgentContext, AgentTask


class DemonstrationAgent(BaseAgent):
    """Returns a transparent deterministic result; this is not an LLM agent."""
    async def run(self, task: AgentTask, context: AgentContext) -> dict:
        return {"agent": self.name, "role": self.name.lower().replace(" ", "_"),
                "task": task.description, "input": task.input,
                "execution_mode": "deterministic_mock", "run_id": context.run_id}


FOUNDATIONAL_PROFILES = (
    ("meta", "Meta-Agent", "meta", {"analysis": .75, "research": .45}),
    ("builder", "Builder Agent", "builder", {"coding": .80, "testing": .55}),
    ("worker", "Worker Agent", "worker", {"research": .55, "coding": .55, "analysis": .45}),
    ("memory", "Memory Agent", "memory", {"analysis": .70, "research": .50}),
    ("evaluator", "Evaluator Agent", "evaluator", {"testing": .85, "analysis": .80, "research": .45}),
)
