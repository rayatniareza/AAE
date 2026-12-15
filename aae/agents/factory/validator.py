"""Structured specification and runtime-compatibility validation."""
from __future__ import annotations

import inspect
import json

from aae.agents.governance import GovernanceManager
from aae.agents.runtime.base import BaseAgent
from aae.models import AgentProfile
from .models import AgentCreationRequest, ValidationResult
from .templates import AgentTemplate


class AgentValidator:
    _FORBIDDEN_CONFIG_KEYS = {"code", "python", "shell", "command", "exec", "executable"}

    def validate_request(self, request: AgentCreationRequest, template: AgentTemplate,
                         governance: GovernanceManager) -> ValidationResult:
        errors: list[str] = []
        warnings: list[str] = []
        string_fields = (request.request_id, request.name, request.role, request.description, request.creation_reason)
        if any(not isinstance(value, str) or not value.strip() for value in string_fields):
            errors.append("request id, name, role, and description are required")
        if not isinstance(request.version, int) or request.version < 1:
            errors.append("version must be positive")
        if not isinstance(request.required_skills, dict) or not request.required_skills:
            errors.append("at least one skill and proficiency is required")
        for skill, proficiency in request.required_skills.items() if isinstance(request.required_skills, dict) else ():
            if not isinstance(skill, str) or not skill.strip() or not isinstance(proficiency, (int, float)) or not 0 <= proficiency <= 1:
                errors.append(f"invalid proficiency for skill: {skill}")
        if not isinstance(request.required_capabilities, (tuple, list)) or not request.required_capabilities:
            errors.append("at least one capability is required")
        capability_names = request.required_capabilities if isinstance(request.required_capabilities, (tuple, list)) else ()
        if any(not isinstance(capability, str) or not capability.strip() for capability in capability_names):
            errors.append("capability names must be non-empty")
        if template.expected_capabilities and capability_names and not set(capability_names).intersection(template.expected_capabilities):
            warnings.append("requested capabilities extend beyond the selected template's expected capabilities")
        skill_names = set(request.required_skills) if isinstance(request.required_skills, dict) else set()
        if template.required_skill_names and not set(template.required_skill_names).issubset(skill_names):
            errors.append(f"template requires skills: {', '.join(template.required_skill_names)}")
        runtime_config = request.runtime_config if isinstance(request.runtime_config, dict) else {}
        if not isinstance(request.runtime_config, dict):
            errors.append("runtime configuration must be an object")
        unknown_config = set(runtime_config) - set(template.allowed_config_keys)
        if unknown_config:
            errors.append(f"runtime configuration keys are not supported: {', '.join(sorted(unknown_config))}")
        if "output_label" in runtime_config and not isinstance(runtime_config["output_label"], str):
            errors.append("output_label must be a string")
        if "max_output_items" in runtime_config and (not isinstance(runtime_config["max_output_items"], int) or runtime_config["max_output_items"] < 0):
            errors.append("max_output_items must be a non-negative integer")
        dangerous = self._FORBIDDEN_CONFIG_KEYS.intersection(runtime_config)
        if dangerous:
            errors.append(f"executable configuration is forbidden: {', '.join(sorted(dangerous))}")
        try:
            json.dumps(runtime_config)
        except (TypeError, ValueError):
            errors.append("runtime configuration must be JSON serializable")
        permission_fields_valid = all(isinstance(values, (tuple, list)) and all(isinstance(v, str) for v in values)
                                      for values in (request.requested_permissions, request.permitted_tools))
        if not permission_fields_valid:
            errors.append("requested permissions and tools must be lists of strings")
        else:
            errors.extend(governance.validate_requested_permissions(
                set(template.default_permissions) | set(request.requested_permissions),
                request.permitted_tools, template_tools=template.allowed_tools))
        if request.originating_agent_id:
            warnings.append("originating agent is provenance only and cannot approve this candidate")
        return ValidationResult(not errors, tuple(errors), tuple(warnings))

    def validate_candidate(self, request: AgentCreationRequest, template: AgentTemplate,
                           candidate: AgentProfile, runtime_agent: BaseAgent) -> ValidationResult:
        errors: list[str] = []
        if candidate.status.value != "testing":
            errors.append("candidate must be provisioned in TESTING status")
        if candidate.agent_id != runtime_agent.agent_id:
            errors.append("runtime candidate identity does not match profile")
        if not isinstance(runtime_agent, BaseAgent) or not inspect.iscoroutinefunction(runtime_agent.run):
            errors.append("runtime implementation must satisfy the async BaseAgent contract")
        missing_caps = set(request.required_capabilities) - {cap.name for cap in candidate.capabilities}
        if missing_caps:
            errors.append(f"candidate is missing capabilities: {', '.join(sorted(missing_caps))}")
        missing_inputs = set(template.required_inputs) - {"task.description", "task.input"}
        if missing_inputs:
            errors.append(f"unsupported required input contracts: {', '.join(sorted(missing_inputs))}")
        return ValidationResult(not errors, tuple(errors))
