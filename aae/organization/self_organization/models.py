"""Inspectable task requirements, team, evaluation, and reorganization contracts."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from aae.models import AgentTask, utc_now


class TeamStatus(str, Enum):
    PROPOSED = "PROPOSED"
    EVALUATING = "EVALUATING"
    APPROVED = "APPROVED"
    READY = "READY"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    RECONFIGURING = "RECONFIGURING"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    ARCHIVED = "ARCHIVED"


class ProposalStatus(str, Enum):
    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    APPLIED = "APPLIED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class TeamRole:
    name: str
    responsibilities: tuple[str, ...] = ()
    preferred_profile_role: str | None = None
    required_skills: dict[str, float] = field(default_factory=dict)
    required_capabilities: dict[str, float] = field(default_factory=dict)


@dataclass
class TaskRequirements:
    task_id: str
    description: str
    required_skills: dict[str, float]
    required_capabilities: dict[str, float] = field(default_factory=dict)
    complexity: float = 1.0
    expected_deliverables: tuple[str, ...] = ()
    responsibilities: tuple[TeamRole, ...] = ()
    execution_constraints: dict[str, Any] = field(default_factory=dict)
    required_tools: tuple[str, ...] = ()
    required_permissions: tuple[str, ...] = ()
    resource_budget: float = 10.0
    maximum_team_size: int = 5
    minimum_coverage: float = .65
    preferred_roles: tuple[str, ...] = ()
    requested_by: str = "self_organization_engine"
    source_task: AgentTask | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "description": self.description,
                "required_skills": self.required_skills, "required_capabilities": self.required_capabilities,
                "complexity": self.complexity, "expected_deliverables": list(self.expected_deliverables),
                "responsibilities": [{"name": r.name, "responsibilities": list(r.responsibilities),
                                      "preferred_profile_role": r.preferred_profile_role,
                                      "required_skills": r.required_skills,
                                      "required_capabilities": r.required_capabilities} for r in self.responsibilities],
                "execution_constraints": self.execution_constraints,
                "required_tools": list(self.required_tools), "required_permissions": list(self.required_permissions),
                "resource_budget": self.resource_budget, "maximum_team_size": self.maximum_team_size,
                "minimum_coverage": self.minimum_coverage, "preferred_roles": list(self.preferred_roles),
                "requested_by": self.requested_by}


@dataclass
class FormationConstraints:
    max_team_size: int | None = None
    max_cost: float | None = None
    minimum_coverage: float | None = None
    max_candidates: int | None = None


@dataclass
class TeamMember:
    agent_id: str
    assigned_role: str
    responsibilities: list[str] = field(default_factory=list)
    expected_skill_contribution: dict[str, float] = field(default_factory=dict)
    rationale: str = ""


@dataclass
class TeamEvaluation:
    team_id: str
    task_id: str
    overall_score: float
    dimension_scores: dict[str, float]
    capability_coverage: dict[str, float]
    skill_coverage: dict[str, float]
    expected_cost: float
    estimated_efficiency: float
    missing_requirements: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rationale: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"team_id": self.team_id, "task_id": self.task_id,
                "overall_score": self.overall_score, "dimension_scores": self.dimension_scores,
                "capability_coverage": self.capability_coverage, "skill_coverage": self.skill_coverage,
                "expected_cost": self.expected_cost, "estimated_efficiency": self.estimated_efficiency,
                "missing_requirements": self.missing_requirements, "conflicts": self.conflicts,
                "warnings": self.warnings, "rationale": self.rationale}


@dataclass
class TeamLifecycleEvent:
    event_id: str
    team_id: str
    from_status: TeamStatus
    to_status: TeamStatus
    occurred_at: datetime
    actor_id: str
    reason: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "team_id": self.team_id,
                "from_status": self.from_status.value, "to_status": self.to_status.value,
                "occurred_at": self.occurred_at.isoformat(), "actor_id": self.actor_id,
                "reason": self.reason, "details": self.details}


@dataclass
class Team:
    team_id: str
    members: list[TeamMember]
    requirements: TaskRequirements
    formation_strategy: str
    capability_coverage: dict[str, float]
    evaluation_results: list[TeamEvaluation]
    status: TeamStatus
    created_at: datetime
    revision: int = 1
    provenance: dict[str, Any] = field(default_factory=dict)
    reorganization_history: list[str] = field(default_factory=list)
    lifecycle_history: list[TeamLifecycleEvent] = field(default_factory=list)
    roles: list[TeamRole] = field(default_factory=list)
    constraints: FormationConstraints = field(default_factory=FormationConstraints)
    last_reorganized_at: datetime | None = None

    @property
    def agent_ids(self) -> list[str]:
        return [member.agent_id for member in self.members]

    def to_dict(self) -> dict[str, Any]:
        return {"team_id": self.team_id, "members": [{"agent_id": m.agent_id, "assigned_role": m.assigned_role,
                "responsibilities": m.responsibilities, "expected_skill_contribution": m.expected_skill_contribution,
                "rationale": m.rationale} for m in self.members], "requirements": self.requirements.to_dict(),
                "formation_strategy": self.formation_strategy, "capability_coverage": self.capability_coverage,
                "evaluation_results": [e.to_dict() for e in self.evaluation_results], "status": self.status.value,
                "created_at": self.created_at.isoformat(), "revision": self.revision,
                "provenance": self.provenance, "reorganization_history": self.reorganization_history,
                "lifecycle_history": [event.to_dict() for event in self.lifecycle_history],
                "last_reorganized_at": self.last_reorganized_at.isoformat() if self.last_reorganized_at else None,
                "constraints": {"max_team_size": self.constraints.max_team_size,
                                "max_cost": self.constraints.max_cost,
                                "minimum_coverage": self.constraints.minimum_coverage,
                                "max_candidates": self.constraints.max_candidates},
                "roles": [{"name": r.name, "responsibilities": list(r.responsibilities),
                           "preferred_profile_role": r.preferred_profile_role,
                           "required_skills": r.required_skills,
                           "required_capabilities": r.required_capabilities} for r in self.roles]}


@dataclass
class TeamFormationResult:
    team: Team
    evaluation: TeamEvaluation
    rationale: list[str]
    recommendations: list["AgentCreationRecommendation"] = field(default_factory=list)

    @property
    def suitable(self) -> bool:
        return self.team.status == TeamStatus.READY

    def to_dict(self) -> dict[str, Any]:
        return {"team": self.team.to_dict(), "evaluation": self.evaluation.to_dict(),
                "rationale": self.rationale, "recommendations": [r.to_dict() for r in self.recommendations],
                "suitable": self.suitable}


@dataclass
class ReorganizationProposal:
    proposal_id: str
    team_id: str
    reason: str
    previous_agent_ids: list[str]
    proposed_agent_ids: list[str]
    proposed_members: list[TeamMember]
    requirements: TaskRequirements
    evaluation_before: TeamEvaluation
    evaluation_after: TeamEvaluation
    improvement: float
    recommended: bool
    created_by: str
    created_at: datetime
    status: ProposalStatus = ProposalStatus.PROPOSED
    approved_by: str | None = None
    no_change_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"proposal_id": self.proposal_id, "team_id": self.team_id, "reason": self.reason,
                "previous_agent_ids": self.previous_agent_ids, "proposed_agent_ids": self.proposed_agent_ids,
                "evaluation_before": self.evaluation_before.to_dict(),
                "evaluation_after": self.evaluation_after.to_dict(), "improvement": self.improvement,
                "recommended": self.recommended, "created_by": self.created_by,
                "created_at": self.created_at.isoformat(), "status": self.status.value,
                "approved_by": self.approved_by, "no_change_reason": self.no_change_reason}


@dataclass
class AgentCreationRecommendation:
    missing_requirement: str
    skill: str
    proficiency: float
    reason: str
    submitted: bool = False
    candidate_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"missing_requirement": self.missing_requirement, "skill": self.skill,
                "proficiency": self.proficiency, "reason": self.reason,
                "submitted": self.submitted, "candidate_id": self.candidate_id}


def create_lifecycle_event(team_id: str, previous: TeamStatus, target: TeamStatus,
                           actor_id: str, reason: str, details: dict[str, Any] | None = None) -> TeamLifecycleEvent:
    return TeamLifecycleEvent(str(uuid4()), team_id, previous, target, utc_now(), actor_id, reason, details or {})
