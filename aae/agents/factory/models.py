"""Agent Factory request, validation, evaluation, and lifecycle contracts."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from aae.models import AgentProfile, AgentResult, utc_now


@dataclass(frozen=True)
class CreationProposal:
    decision: str
    reason: str
    expected_value: float = 0.0
    candidate: AgentProfile | None = None


class AgentCreationState(str, Enum):
    REQUESTED = "REQUESTED"
    SPECIFICATION_VALIDATION = "SPECIFICATION_VALIDATION"
    BUILDING = "BUILDING"
    TESTING = "TESTING"
    EVALUATION = "EVALUATION"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REGISTERED = "REGISTERED"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    ARCHIVED = "ARCHIVED"


@dataclass
class AgentCreationRequest:
    name: str
    role: str
    description: str
    required_skills: dict[str, float]
    required_capabilities: tuple[str, ...]
    permitted_tools: tuple[str, ...] = ()
    requested_permissions: tuple[str, ...] = ()
    runtime_config: dict[str, Any] = field(default_factory=dict)
    creation_reason: str = ""
    originating_agent_id: str | None = None
    version: int = 1
    template_id: str | None = None
    request_id: str = field(default_factory=lambda: str(uuid4()))
    agent_id: str | None = None


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"valid": self.valid, "errors": list(self.errors), "warnings": list(self.warnings)}


@dataclass(frozen=True)
class AgentEvaluation:
    candidate_id: str
    score: float
    eligible_for_approval: bool
    passed_tasks: int
    total_tasks: int
    elapsed_seconds: float
    estimated_cost: float
    results: tuple[AgentResult, ...]
    errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"candidate_id": self.candidate_id, "score": self.score,
                "eligible_for_approval": self.eligible_for_approval,
                "passed_tasks": self.passed_tasks, "total_tasks": self.total_tasks,
                "elapsed_seconds": self.elapsed_seconds, "estimated_cost": self.estimated_cost,
                "results": [result.to_dict() for result in self.results], "errors": list(self.errors)}


@dataclass(frozen=True)
class FactoryLifecycleEvent:
    event_id: str
    candidate_id: str
    from_state: AgentCreationState | None
    to_state: AgentCreationState
    actor_id: str
    occurred_at: datetime
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "candidate_id": self.candidate_id,
                "from_state": self.from_state.value if self.from_state else None,
                "to_state": self.to_state.value, "actor_id": self.actor_id,
                "occurred_at": self.occurred_at.isoformat(), "reason": self.reason,
                "details": self.details}


@dataclass
class CreationRecord:
    candidate_id: str
    request: AgentCreationRequest
    state: AgentCreationState = AgentCreationState.REQUESTED
    events: list[FactoryLifecycleEvent] = field(default_factory=list)
    validation: ValidationResult | None = None
    evaluation: AgentEvaluation | None = None
    rejection_reason: str | None = None
    approved_by: str | None = None
    template_id: str | None = None
    candidate_profile: AgentProfile | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"candidate_id": self.candidate_id, "request_id": self.request.request_id,
                "state": self.state.value, "events": [event.to_dict() for event in self.events],
                "validation": self.validation.to_dict() if self.validation else None,
                "evaluation": self.evaluation.to_dict() if self.evaluation else None,
                "rejection_reason": self.rejection_reason, "approved_by": self.approved_by,
                "template_id": self.template_id,
                "candidate_profile": self.candidate_profile.to_dict() if self.candidate_profile else None}


def new_event_id() -> str:
    return str(uuid4())


def now() -> datetime:
    return utc_now()
