"""Reusable, declarative creation templates; templates contain no agent code."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AgentTemplate:
    template_id: str
    required_skill_names: tuple[str, ...]
    expected_capabilities: tuple[str, ...]
    required_inputs: tuple[str, ...]
    expected_outputs: tuple[str, ...]
    default_permissions: tuple[str, ...] = ("local_compute",)
    allowed_tools: tuple[str, ...] = ()
    default_config: dict[str, Any] = field(default_factory=dict)
    allowed_config_keys: tuple[str, ...] = ("output_label", "max_output_items")
    validation_inputs: tuple[dict[str, Any], ...] = ({"sample": "factory-validation"},)
    minimum_score: float = 1.0


class TemplateCatalog:
    def __init__(self, templates: tuple[AgentTemplate, ...] | None = None) -> None:
        source = templates or default_templates()
        self._templates = {template.template_id: template for template in source}
        for alias, template_id in (("research agent", "research"), ("analysis agent", "analysis"),
                                   ("coding agent", "coding"), ("planning agent", "planning"),
                                   ("critic agent", "critic")):
            self._templates[alias] = self._templates[template_id]

    def get(self, template_id: str) -> AgentTemplate:
        try:
            return self._templates[template_id.strip().lower()]
        except KeyError as exc:
            raise KeyError(f"unknown agent template: {template_id}") from exc

    def all(self) -> tuple[AgentTemplate, ...]:
        return tuple({template.template_id: template for template in self._templates.values()}.values())


def default_templates() -> tuple[AgentTemplate, ...]:
    contracts = ("task_id", "status", "template_id", "input_keys")
    validation = ({"sample": "factory-validation"}, {"sample": "structured-output-check", "sequence": 2})
    return (
        AgentTemplate("research", ("research",), ("research", "source_synthesis"), ("task.description", "task.input"), contracts, allowed_tools=("search",), default_config={"output_label": "research"}, validation_inputs=validation),
        AgentTemplate("analysis", ("analysis",), ("analysis", "structured_analysis"), ("task.description", "task.input"), contracts, allowed_tools=("calculator",), default_config={"output_label": "analysis"}, validation_inputs=validation),
        AgentTemplate("coding", ("coding",), ("coding", "code_review"), ("task.description", "task.input"), contracts, default_config={"output_label": "coding"}, validation_inputs=validation),
        AgentTemplate("planning", ("planning",), ("planning", "task_decomposition"), ("task.description", "task.input"), contracts, default_config={"output_label": "planning"}, validation_inputs=validation),
        AgentTemplate("critic", ("critique",), ("critique", "quality_review"), ("task.description", "task.input"), contracts, default_config={"output_label": "critic"}, validation_inputs=validation),
        AgentTemplate("custom", (), (), ("task.description", "task.input"), contracts, default_config={"output_label": "custom"}, validation_inputs=validation, minimum_score=1.0),
    )
