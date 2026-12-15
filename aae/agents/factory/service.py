"""Governed factory service coordinating specification, build, test, and approval."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import re
from time import perf_counter
from typing import Any
from uuid import uuid4

from aae.agents.factory.builder import AgentBuilder, BuiltCandidate, ConfigurationDrivenBuilder
from aae.agents.factory.exceptions import CandidateNotFoundError, DuplicateCreationError, InvalidCreationStateError
from aae.agents.factory.models import (AgentCreationRequest, AgentCreationState, AgentEvaluation,
                                       CreationProposal, CreationRecord, FactoryLifecycleEvent,
                                       ValidationResult, new_event_id, now)
from aae.agents.factory.provisioner import AgentProvisioner
from aae.agents.factory.templates import AgentTemplate, TemplateCatalog
from aae.agents.factory.validator import AgentValidator
from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.agents.runtime.executor import AgentRuntime
from aae.models import AgentProfile, AgentStatus, AgentTask


TRANSITIONS = {
    AgentCreationState.REQUESTED: {AgentCreationState.SPECIFICATION_VALIDATION},
    AgentCreationState.SPECIFICATION_VALIDATION: {AgentCreationState.BUILDING, AgentCreationState.REJECTED},
    AgentCreationState.BUILDING: {AgentCreationState.TESTING, AgentCreationState.FAILED},
    AgentCreationState.TESTING: {AgentCreationState.EVALUATION, AgentCreationState.FAILED},
    AgentCreationState.EVALUATION: {AgentCreationState.PENDING_APPROVAL, AgentCreationState.FAILED},
    AgentCreationState.PENDING_APPROVAL: {AgentCreationState.APPROVED, AgentCreationState.REJECTED},
    AgentCreationState.APPROVED: {AgentCreationState.REGISTERED, AgentCreationState.FAILED},
    AgentCreationState.REGISTERED: {AgentCreationState.ACTIVE, AgentCreationState.ARCHIVED},
    AgentCreationState.ACTIVE: {AgentCreationState.ARCHIVED},
    AgentCreationState.REJECTED: {AgentCreationState.ARCHIVED},
    AgentCreationState.FAILED: {AgentCreationState.ARCHIVED},
    AgentCreationState.ARCHIVED: set(),
}


class FactoryLifecycle:
    def __init__(self, registry: AgentRegistry | None = None) -> None:
        self.registry = registry

    def start(self, record: CreationRecord) -> None:
        event = FactoryLifecycleEvent(new_event_id(), record.candidate_id, None,
                                      AgentCreationState.REQUESTED, "agent_factory", now(), "request_received")
        record.events.append(event)
        self._audit(event)

    def transition(self, record: CreationRecord, target: AgentCreationState, *, actor_id: str,
                   reason: str = "", details: dict[str, Any] | None = None) -> FactoryLifecycleEvent:
        if target not in TRANSITIONS[record.state]:
            raise InvalidCreationStateError(f"invalid factory transition: {record.state.value} -> {target.value}")
        event = FactoryLifecycleEvent(new_event_id(), record.candidate_id, record.state, target,
                                      actor_id, now(), reason, details or {})
        record.state = target
        record.events.append(event)
        self._audit(event)
        return event

    def _audit(self, event: FactoryLifecycleEvent) -> None:
        if self.registry is not None:
            self.registry.record_factory_event(event.candidate_id, f"state_{event.to_state.value.lower()}",
                actor=event.actor_id, details={"from_state": event.from_state.value if event.from_state else None,
                                              "reason": event.reason, **event.details})


class AgentFactory:
    """Governed Agent Factory. `propose()` retains the former experiment helper API."""
    def __init__(self, registry: AgentRegistry | None = None, governance: GovernanceManager | None = None,
                 runtime: AgentRuntime | None = None, *, templates: TemplateCatalog | None = None,
                 builder: AgentBuilder | None = None, validator: AgentValidator | None = None) -> None:
        self.registry, self.governance, self.runtime = registry, governance, runtime
        self.templates = templates or TemplateCatalog()
        self.builder = builder or ConfigurationDrivenBuilder()
        self.validator = validator or AgentValidator()
        self.lifecycle = FactoryLifecycle(registry)
        self._provisioner = AgentProvisioner(registry, governance) if registry and governance else None
        self._records: dict[str, CreationRecord] = {}
        self._request_index: dict[str, str] = {}
        self._candidates: dict[str, BuiltCandidate] = {}

    def propose(self, skill: str, expected_quality_gain: float, creation_cost: float,
                operation_cost: float, risk: float, current_count: int) -> CreationProposal:
        """Backward-compatible expected-value proposal used by the experiment benchmark."""
        if current_count >= 12:
            return CreationProposal("do_not_create", "agent_limit_reached")
        value = expected_quality_gain - .3 * creation_cost - .2 * operation_cost - .5 * risk
        if value <= .15:
            return CreationProposal("do_not_create", "expected_value_below_threshold", value)
        candidate = AgentProfile(agent_id=f"specialist_{skill.lower()}_{current_count + 1}",
                                 name=f"{skill.title()} Specialist", role=f"specialist:{skill}",
                                 skills={skill: .85}, quality=.65, reliability=.75,
                                 cost=max(operation_cost, .1), permissions=frozenset({"local_compute"}),
                                 status=AgentStatus.TESTING)
        return CreationProposal("propose_new_agent", "validated_profile_requires_experiment", value, candidate)

    def create_agent(self, request: AgentCreationRequest) -> str:
        self._require_infrastructure()
        candidate_id = request.agent_id or self._make_id(request)
        if request.request_id in self._request_index:
            raise DuplicateCreationError(f"request already submitted: {request.request_id}")
        try:
            self.registry.get(candidate_id)
        except KeyError:
            pass
        else:
            raise DuplicateCreationError(f"agent id already exists: {candidate_id}")
        record = CreationRecord(candidate_id, deepcopy(request))
        self._records[candidate_id] = record
        self._request_index[request.request_id] = candidate_id
        self.lifecycle.start(record)
        self.lifecycle.transition(record, AgentCreationState.SPECIFICATION_VALIDATION, actor_id="agent_factory")
        try:
            template = self.templates.get(request.template_id or request.role)
        except KeyError as exc:
            record.validation = ValidationResult(False, (str(exc),))
            record.rejection_reason = "unknown_template"
            self.lifecycle.transition(record, AgentCreationState.REJECTED, actor_id="agent_factory", reason=str(exc))
            return candidate_id
        record.template_id = template.template_id
        validation = self.validator.validate_request(request, template, self.governance)
        record.validation = validation
        if not validation.valid:
            record.rejection_reason = "; ".join(validation.errors)
            self.lifecycle.transition(record, AgentCreationState.REJECTED, actor_id="agent_factory",
                                      reason="specification_validation_failed", details={"errors": list(validation.errors)})
            return candidate_id
        self.lifecycle.transition(record, AgentCreationState.BUILDING, actor_id="agent_factory", reason="specification_valid")
        try:
            built = self.builder.build(request, template, candidate_id)
            candidate_validation = self.validator.validate_candidate(request, template, built.profile, built.runtime_agent)
            if not candidate_validation.valid:
                record.validation = candidate_validation
                raise ValueError("candidate validation failed: " + "; ".join(candidate_validation.errors))
            record.validation = ValidationResult(True, warnings=validation.warnings)
            record.candidate_profile = deepcopy(built.profile)
            self._candidates[candidate_id] = built
            self.lifecycle.transition(record, AgentCreationState.TESTING, actor_id="agent_factory", reason="candidate_built")
            self._provisioner.provision_candidate(built.profile)
            self.registry.record_factory_event(candidate_id, "candidate_provisioned", actor="agent_factory",
                                               details={"request_id": request.request_id, "template_id": template.template_id})
            return candidate_id
        except Exception as exc:
            record.rejection_reason = str(exc)
            if record.state in TRANSITIONS and AgentCreationState.FAILED in TRANSITIONS[record.state]:
                self.lifecycle.transition(record, AgentCreationState.FAILED, actor_id="agent_factory", reason="build_or_provision_failed", details={"error": str(exc)})
            if candidate_id in self._candidates:
                try:
                    self._provisioner.archive(candidate_id, "agent_factory", "candidate provisioning failed")
                except (KeyError, ValueError):
                    pass
            return candidate_id

    def validate_agent(self, candidate_id: str) -> ValidationResult:
        record = self._get_record(candidate_id)
        if candidate_id not in self._candidates:
            return record.validation or ValidationResult(False, ("candidate has not been built",))
        built = self._candidates[candidate_id]
        result = self.validator.validate_candidate(record.request, built.template, built.profile, built.runtime_agent)
        record.validation = result
        return result

    async def evaluate_agent(self, candidate_id: str) -> AgentEvaluation:
        self._require_infrastructure()
        record = self._get_record(candidate_id)
        if record.state != AgentCreationState.TESTING:
            raise InvalidCreationStateError("only TESTING candidates can be evaluated")
        validation = self.validate_agent(candidate_id)
        if not validation.valid:
            self.lifecycle.transition(record, AgentCreationState.FAILED, actor_id="agent_factory", reason="candidate_validation_failed", details={"errors": list(validation.errors)})
            self._provisioner.archive(candidate_id, "agent_factory", "candidate validation failed")
            evaluation = AgentEvaluation(candidate_id, 0.0, False, 0, 0, 0.0, 0.0, (), validation.errors)
            record.evaluation = evaluation
            return evaluation
        self.lifecycle.transition(record, AgentCreationState.EVALUATION, actor_id="agent_factory", reason="runtime_tests_started")
        built = self._candidates[candidate_id]
        tasks = [AgentTask(task_id=f"{candidate_id}-validation-{index+1}",
                           description=f"Factory validation task {index+1}", input=dict(inputs))
                 for index, inputs in enumerate(built.template.validation_inputs)]
        started = perf_counter()
        results = []
        errors: list[str] = []
        for task in tasks:
            result = await self.runtime.execute_validation(built.runtime_agent, task)
            results.append(result)
            if not result.success:
                errors.append(result.error or "validation task failed")
                continue
            if not isinstance(result.output, dict):
                errors.append("agent returned a non-structured output")
            else:
                missing = set(built.template.expected_outputs) - set(result.output)
                if missing:
                    errors.append(f"agent output missing fields: {', '.join(sorted(missing))}")
        elapsed = perf_counter() - started
        passed = len(tasks) - sum(1 for result in results if not result.success)
        contract_errors = sum(1 for error in errors if error.startswith("agent returned") or error.startswith("agent output"))
        effective_passed = max(0, passed - contract_errors)
        score = effective_passed / len(tasks) if tasks else 0.0
        cost = sum(result.resources.get("estimated_cost", 0.0) for result in results)
        eligible = score >= built.template.minimum_score and not errors
        evaluation = AgentEvaluation(candidate_id, score, eligible, effective_passed, len(tasks), elapsed, cost,
                                     tuple(results), tuple(errors))
        record.evaluation = evaluation
        self.registry.record_evaluation(candidate_id, evaluation.to_dict(), actor="agent_factory.evaluator")
        self.registry.record_factory_event(candidate_id, "evaluation_completed", actor="agent_factory",
                                           details={"score": score, "eligible": eligible, "errors": errors})
        if eligible:
            self.lifecycle.transition(record, AgentCreationState.PENDING_APPROVAL, actor_id="agent_factory",
                                      reason="evaluation_passed", details={"score": score})
        else:
            self.lifecycle.transition(record, AgentCreationState.FAILED, actor_id="agent_factory",
                                      reason="evaluation_failed", details={"errors": errors, "score": score})
            record.rejection_reason = "; ".join(errors) or "evaluation threshold not met"
            self._provisioner.archive(candidate_id, "agent_factory", record.rejection_reason)
        return evaluation

    def approve_agent(self, candidate_id: str, approver_id: str) -> CreationRecord:
        record = self._get_record(candidate_id)
        if record.state != AgentCreationState.PENDING_APPROVAL:
            raise InvalidCreationStateError("candidate is not pending approval")
        self.governance.approve_creation(candidate_id, approver_id=approver_id,
                                         origin_agent_id=record.request.originating_agent_id)
        record.approved_by = approver_id
        self.lifecycle.transition(record, AgentCreationState.APPROVED, actor_id=approver_id, reason="governance_approved")
        self.lifecycle.transition(record, AgentCreationState.REGISTERED, actor_id="agent_factory", reason="registry_candidate_retained")
        self.registry.record_factory_event(candidate_id, "creation_approved", actor=approver_id,
                                           details={"request_id": record.request.request_id})
        return deepcopy(record)

    def reject_agent(self, candidate_id: str, approver_id: str, reason: str) -> CreationRecord:
        record = self._get_record(candidate_id)
        if record.state != AgentCreationState.PENDING_APPROVAL:
            raise InvalidCreationStateError("candidate is not pending approval")
        self.governance.reject_creation(candidate_id, approver_id=approver_id, reason=reason,
                                        origin_agent_id=record.request.originating_agent_id)
        record.rejection_reason = reason
        self.lifecycle.transition(record, AgentCreationState.REJECTED, actor_id=approver_id, reason=reason)
        self._provisioner.archive(candidate_id, approver_id, reason)
        self.registry.record_factory_event(candidate_id, "creation_rejected", actor=approver_id,
                                           details={"reason": reason})
        return deepcopy(record)

    def activate_agent(self, candidate_id: str) -> AgentProfile:
        record = self._get_record(candidate_id)
        if record.state != AgentCreationState.REGISTERED or not record.approved_by:
            raise InvalidCreationStateError("candidate must be approved and registered before activation")
        profile = self._provisioner.activate_approved(candidate_id, record.approved_by)
        self.lifecycle.transition(record, AgentCreationState.ACTIVE, actor_id=record.approved_by,
                                  reason="approved_candidate_activated")
        self.registry.record_factory_event(candidate_id, "candidate_activated", actor=record.approved_by,
                                           details={"version": profile.version})
        return profile

    def archive_agent(self, candidate_id: str, actor_id: str, reason: str) -> AgentProfile:
        record = self._get_record(candidate_id)
        if AgentCreationState.ARCHIVED not in TRANSITIONS[record.state]:
            raise InvalidCreationStateError(f"candidate cannot be archived from {record.state.value}")
        current = self.registry.get(candidate_id)
        profile = current if current.status == AgentStatus.ARCHIVED else self._provisioner.archive(candidate_id, actor_id, reason)
        self.lifecycle.transition(record, AgentCreationState.ARCHIVED, actor_id=actor_id, reason=reason)
        return profile

    def candidate_ids(self) -> list[str]:
        return list(self._records)

    def get_creation_status(self, candidate_id: str) -> CreationRecord:
        resolved = self._request_index.get(candidate_id, candidate_id)
        return deepcopy(self._get_record(resolved))

    def get_runtime_agent(self, candidate_id: str):
        """Return the constructed implementation for runtime composition/integration."""
        self._get_record(candidate_id)
        try:
            return self._candidates[candidate_id].runtime_agent
        except KeyError as exc:
            raise CandidateNotFoundError(f"candidate has no built runtime agent: {candidate_id}") from exc

    def _get_record(self, candidate_id: str) -> CreationRecord:
        resolved = self._request_index.get(candidate_id, candidate_id)
        try:
            return self._records[resolved]
        except KeyError as exc:
            raise CandidateNotFoundError(f"unknown factory candidate: {candidate_id}") from exc

    @staticmethod
    def _make_id(request: AgentCreationRequest) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", request.name.lower()).strip("_") or "agent"
        return f"{slug}_{request.request_id[:8]}"

    def _require_infrastructure(self) -> None:
        if not (self.registry and self.governance and self.runtime and self._provisioner):
            raise RuntimeError("AgentFactory must be initialized with registry, governance, and runtime")


GovernedAgentFactory = AgentFactory
