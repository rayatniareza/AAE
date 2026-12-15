"""Governed dynamic team formation and reorganization service."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from uuid import uuid4

from aae.agents.factory import AgentFactory
from aae.agents.factory.models import AgentCreationRequest
from aae.agents.governance import GovernanceManager
from aae.agents.registry import AgentRegistry
from aae.models import AgentTask, utc_now
from .exceptions import IneligibleAgentError, InvalidReorganizationError, InvalidTeamStateError, TeamNotFoundError
from .models import (AgentCreationRecommendation, FormationConstraints, ProposalStatus,
                    ReorganizationProposal, TaskRequirements, Team, TeamEvaluation,
                    TeamFormationResult, TeamLifecycleEvent, TeamMember, TeamRole, TeamStatus,
                    create_lifecycle_event)
from .policies import SelfOrganizationPolicy
from .repository import InMemoryTeamRepository, TeamRepository
from .team_builder import TeamBuilder
from .team_evaluator import TeamEvaluator


TEAM_TRANSITIONS = {
    TeamStatus.PROPOSED: {TeamStatus.EVALUATING, TeamStatus.REJECTED, TeamStatus.FAILED},
    TeamStatus.EVALUATING: {TeamStatus.READY, TeamStatus.REJECTED, TeamStatus.FAILED},
    TeamStatus.READY: {TeamStatus.APPROVED, TeamStatus.ACTIVE, TeamStatus.RECONFIGURING, TeamStatus.REJECTED, TeamStatus.ARCHIVED},
    TeamStatus.APPROVED: {TeamStatus.READY, TeamStatus.ARCHIVED},
    TeamStatus.ACTIVE: {TeamStatus.COMPLETED, TeamStatus.RECONFIGURING, TeamStatus.ARCHIVED, TeamStatus.FAILED},
    TeamStatus.RECONFIGURING: {TeamStatus.ACTIVE, TeamStatus.READY, TeamStatus.FAILED},
    TeamStatus.COMPLETED: {TeamStatus.ARCHIVED},
    TeamStatus.REJECTED: {TeamStatus.ARCHIVED},
    TeamStatus.FAILED: {TeamStatus.ARCHIVED},
    TeamStatus.ARCHIVED: set(),
}


class SelfOrganizationEngine:
    def __init__(self, registry: AgentRegistry, governance: GovernanceManager, *,
                 policy: SelfOrganizationPolicy | None = None,
                 repository: TeamRepository | None = None,
                 factory: AgentFactory | None = None) -> None:
        self.registry, self.governance = registry, governance
        self.policy = policy or SelfOrganizationPolicy()
        self.repository = repository or InMemoryTeamRepository()
        self.factory = factory
        self.builder = TeamBuilder(registry, governance, self.policy)
        self.evaluator = TeamEvaluator(registry, governance, self.policy)
        self._audit: list[dict] = []
        self._factory_requests: dict[tuple[str, str], str] = {}

    def analyze_task(self, task: AgentTask) -> TaskRequirements:
        data = dict(task.input)
        nested = data.get("requirements")
        if isinstance(nested, dict):
            data = {**data, **nested}
        skills = dict(task.required_skills)
        skills.update(self._level_map(data.get("required_skills", {}), "skill"))
        capabilities = self._level_map(data.get("required_capabilities", {}), "capability")
        complexity = self._complexity(data.get("complexity"))
        deliverables = data.get("expected_deliverables", data.get("deliverables", ()))
        if isinstance(deliverables, str):
            deliverables = (deliverables,)
        responsibilities = self._responsibilities(data.get("subtasks", data.get("responsibilities", ())))
        constraints = data.get("execution_constraints", {})
        if not isinstance(constraints, dict):
            constraints = {}
        resource_budget = task.max_cost if task.max_cost is not None else float(
            data.get("resource_budget", data.get("max_cost", constraints.get("max_cost", self.policy.max_cost))))
        maximum_team_size = int(data.get("maximum_team_size", data.get("max_team_size", self.policy.max_team_size)))
        minimum_coverage = float(data.get("minimum_coverage", self.policy.minimum_coverage))
        required_tools = self._string_tuple(data.get("required_tools", ()))
        required_permissions = self._string_tuple(data.get("required_permissions", ()))
        preferred_roles = self._string_tuple(data.get("preferred_roles", ()))
        requirements = TaskRequirements(task.task_id, task.description, skills, capabilities, complexity,
            self._string_tuple(deliverables), responsibilities, constraints, required_tools, required_permissions,
            resource_budget, maximum_team_size, minimum_coverage, preferred_roles,
            str(data.get("requested_by", "self_organization_engine")), task)
        if requirements.maximum_team_size < 1:
            raise ValueError("maximum_team_size must be at least one")
        if requirements.resource_budget <= 0:
            raise ValueError("resource budget must be positive")
        if not 0 <= requirements.minimum_coverage <= 1:
            raise ValueError("minimum coverage must be in [0, 1]")
        self._audit_event(f"task:{task.task_id}", "task_analyzed", "self_organization_engine",
                          {"requirements": requirements.to_dict()})
        return requirements

    def form_team(self, task: AgentTask, constraints: FormationConstraints | dict | None = None) -> TeamFormationResult:
        requirements = self.analyze_task(task)
        formation_constraints = self._constraints(constraints)
        team_id = f"team_{uuid4().hex[:12]}"
        members, coverage, _, roles, rationale = self.builder.compose(requirements, formation_constraints)
        for member in members:
            member.rationale = next((line for line in rationale if f"({member.agent_id})" in line), "")
        team = Team(team_id, members, requirements, "selector_ranked_greedy_marginal_coverage",
                    coverage, [], TeamStatus.PROPOSED, utc_now(),
                    provenance={"source_task_id": task.task_id, "requested_by": requirements.requested_by},
                    roles=roles, constraints=formation_constraints)
        team.lifecycle_history.append(create_lifecycle_event(team_id, TeamStatus.PROPOSED, TeamStatus.PROPOSED,
                                     "self_organization_engine", "team_formation_requested",
                                     {"agent_ids": team.agent_ids}))
        self.repository.save_team(team)
        self._audit_event(team_id, "team_formation_requested", "self_organization_engine",
                          {"agent_ids": team.agent_ids, "task_id": task.task_id})
        team = self._transition(team, TeamStatus.EVALUATING, "self_organization_engine", "team_selected")
        evaluation = self.evaluator.evaluate(team, requirements)
        team.evaluation_results.append(evaluation)
        team.capability_coverage = {**evaluation.skill_coverage, **evaluation.capability_coverage}
        coverage_floor = self._coverage_floor(evaluation)
        min_coverage = formation_constraints.minimum_coverage or requirements.minimum_coverage or self.policy.minimum_coverage
        disallowed_missing = any(item.startswith(("tool:", "permission:")) for item in evaluation.missing_requirements)
        suitable = (evaluation.overall_score >= self.policy.minimum_team_score and coverage_floor >= min_coverage
                    and not evaluation.conflicts and not disallowed_missing and bool(team.members))
        target = TeamStatus.READY if suitable else TeamStatus.REJECTED
        team = self._transition(team, target, "self_organization_engine",
                                "team_suitable" if suitable else "team_requirements_not_met",
                                {"evaluation": evaluation.to_dict(), "coverage_floor": coverage_floor})
        recommendations = self._factory_recommendations(requirements, evaluation)
        self._audit_event(team_id, "team_evaluated", "self_organization_engine",
                          {"score": evaluation.overall_score, "suitable": suitable,
                           "missing_requirements": evaluation.missing_requirements})
        return TeamFormationResult(team, evaluation, rationale, recommendations)

    def evaluate_team(self, team: Team | str, task: AgentTask | TaskRequirements) -> TeamEvaluation:
        stored = isinstance(team, str)
        current = self.get_team(team) if stored else deepcopy(team)
        requirements = self.analyze_task(task) if isinstance(task, AgentTask) else task
        evaluation = self.evaluator.evaluate(current, requirements)
        if stored:
            current.evaluation_results.append(evaluation)
            self.repository.save_team(current)
        return evaluation

    def approve_team(self, team_id: str, approver_id: str) -> Team:
        team = self.get_team(team_id)
        if team.status != TeamStatus.READY:
            raise InvalidTeamStateError("only a READY team can be approved")
        initiator = str(team.provenance.get("requested_by", "self_organization_engine"))
        self.governance.authorize_organization_decision(team_id, actor_id=approver_id, decision="approve_team",
                                                        initiator_id=initiator,
                                                        details={"agent_ids": team.agent_ids, "revision": team.revision})
        team = self._transition(team, TeamStatus.APPROVED, approver_id, "governance_approved")
        return team

    def reject_team(self, team_id: str, approver_id: str, reason: str) -> Team:
        team = self.get_team(team_id)
        if team.status != TeamStatus.READY:
            raise InvalidTeamStateError("only a READY team can be rejected")
        self.governance.authorize_organization_decision(team_id, actor_id=approver_id,
            decision="reject_team", initiator_id=str(team.provenance.get("requested_by", "self_organization_engine")),
            details={"reason": reason, "agent_ids": team.agent_ids})
        return self._transition(team, TeamStatus.REJECTED, approver_id, reason)

    def activate_team(self, team_id: str) -> Team:
        team = self.get_team(team_id)
        if team.status != TeamStatus.APPROVED:
            raise InvalidTeamStateError("team must be governance-approved before activation")
        latest = self.evaluator.evaluate(team, team.requirements)
        if not self._evaluation_suitable(latest, team.requirements):
            raise InvalidTeamStateError("team is no longer eligible under current registry and governance state")
        team.evaluation_results.append(latest)
        team = self._transition(team, TeamStatus.READY, "self_organization_engine", "approved_team_ready")
        team = self._transition(team, TeamStatus.ACTIVE, "self_organization_engine", "team_activated")
        self._audit_event(team_id, "team_activated", "self_organization_engine", {"agent_ids": team.agent_ids})
        return team

    def complete_team(self, team_id: str, actor_id: str = "task_orchestrator") -> Team:
        team = self.get_team(team_id)
        return self._transition(team, TeamStatus.COMPLETED, actor_id, "team_work_completed")

    def reorganize_team(self, team_id: str, task: AgentTask, feedback: str | dict | None = None) -> ReorganizationProposal:
        team = self.get_team(team_id)
        if team.status not in (TeamStatus.ACTIVE, TeamStatus.READY):
            raise InvalidTeamStateError("only ACTIVE or READY teams can be reorganized")
        requirements = self.analyze_task(task)
        before_eval = self.evaluator.evaluate(team, requirements)
        members, coverage, _, roles, rationale = self.builder.compose(requirements, team.constraints)
        for member in members:
            member.rationale = next((line for line in rationale if f"({member.agent_id})" in line), "")
        after_team = deepcopy(team)
        after_team.members, after_team.roles, after_team.requirements = members, roles, requirements
        after_team.capability_coverage = coverage
        after_eval = self.evaluator.evaluate(after_team, requirements)
        proposal = self._make_proposal(team, members, roles, requirements, before_eval, after_eval,
                                       self._reason(feedback, "adapt to updated task requirements"),
                                       self._requester(feedback), coverage)
        self._save_proposal_event(team, proposal)
        return proposal

    def add_member(self, team_id: str, agent_id: str, reason: str) -> ReorganizationProposal:
        team = self.get_team(team_id)
        self._ensure_reorganizable(team)
        if agent_id in team.agent_ids:
            raise InvalidReorganizationError(f"agent is already a team member: {agent_id}")
        profile = self.registry.get(agent_id)
        if profile.status.value != "active" or "local_compute" not in profile.permissions:
            raise IneligibleAgentError(f"agent is not eligible for team membership: {agent_id}")
        max_size = min(team.constraints.max_team_size or team.requirements.maximum_team_size, self.policy.max_team_size)
        if len(team.members) >= max_size:
            raise InvalidReorganizationError("team maximum size would be exceeded")
        return self._manual_membership_proposal(team, [*team.agent_ids, agent_id], reason)

    def remove_member(self, team_id: str, agent_id: str, reason: str) -> ReorganizationProposal:
        team = self.get_team(team_id)
        self._ensure_reorganizable(team)
        if agent_id not in team.agent_ids:
            raise InvalidReorganizationError(f"agent is not a team member: {agent_id}")
        return self._manual_membership_proposal(team, [member for member in team.agent_ids if member != agent_id], reason)

    def approve_reorganization(self, proposal_id: str, approver_id: str) -> ReorganizationProposal:
        proposal = self.get_reorganization_proposal(proposal_id)
        if proposal.status != ProposalStatus.PROPOSED:
            raise InvalidReorganizationError("reorganization proposal is no longer pending")
        if not proposal.recommended:
            raise InvalidReorganizationError("reorganization policy does not recommend this change")
        self.governance.authorize_organization_decision(proposal_id, actor_id=approver_id,
            decision="approve_reorganization", initiator_id=proposal.created_by,
            details={"team_id": proposal.team_id, "previous_agent_ids": proposal.previous_agent_ids,
                     "proposed_agent_ids": proposal.proposed_agent_ids})
        proposal.status = ProposalStatus.APPROVED
        proposal.approved_by = approver_id
        self.repository.save_proposal(proposal)
        team = self.get_team(proposal.team_id)
        self._record_team_event(team, "reorganization_approved", approver_id,
                                {"proposal_id": proposal_id, "proposed_agent_ids": proposal.proposed_agent_ids})
        self._audit_event(team.team_id, "reorganization_approved", approver_id, {"proposal_id": proposal_id})
        return deepcopy(proposal)

    def apply_reorganization(self, proposal_id: str) -> Team:
        proposal = self.get_reorganization_proposal(proposal_id)
        if proposal.status != ProposalStatus.APPROVED or not proposal.approved_by:
            raise InvalidReorganizationError("proposal requires governance approval before application")
        team = self.get_team(proposal.team_id)
        if team.agent_ids != proposal.previous_agent_ids:
            raise InvalidReorganizationError("team composition changed after this proposal was created")
        self._ensure_reorganizable(team)
        self._validate_members_active(proposal.proposed_agent_ids)
        proposed_team = deepcopy(team)
        proposed_team.members = deepcopy(proposal.proposed_members)
        proposed_team.requirements = deepcopy(proposal.requirements)
        current_evaluation = self.evaluator.evaluate(proposed_team, proposal.requirements)
        if not self._evaluation_suitable(current_evaluation, proposal.requirements):
            raise InvalidReorganizationError("proposed team no longer satisfies current governance or task constraints")
        proposal.evaluation_after = current_evaluation
        before_status = team.status
        before_ids = team.agent_ids.copy()
        team = self._transition(team, TeamStatus.RECONFIGURING, proposal.approved_by,
                                "approved_reorganization_applying", {"proposal_id": proposal_id})
        team.members = deepcopy(proposal.proposed_members)
        team.requirements = deepcopy(proposal.requirements)
        team.roles = list({role.name: role for role in self.builder._assign_responsibilities(
            self.builder.profiles_for(team.members), team.requirements)[1]}.values())
        team.capability_coverage = {**proposal.evaluation_after.skill_coverage,
                                    **proposal.evaluation_after.capability_coverage}
        team.evaluation_results.append(deepcopy(proposal.evaluation_after))
        team.revision += 1
        team.last_reorganized_at = utc_now()
        team.reorganization_history.append(proposal_id)
        team = self._transition(team, TeamStatus.ACTIVE if before_status == TeamStatus.ACTIVE else TeamStatus.READY,
                                proposal.approved_by, "reorganization_applied",
                                {"proposal_id": proposal_id, "previous_agent_ids": before_ids,
                                 "proposed_agent_ids": team.agent_ids, "before": proposal.evaluation_before.to_dict(),
                                 "after": proposal.evaluation_after.to_dict()})
        self._record_team_event(team, "membership_changed", proposal.approved_by,
                                {"proposal_id": proposal_id, "reason": proposal.reason,
                                 "previous_agent_ids": before_ids, "proposed_agent_ids": team.agent_ids,
                                 "approval": proposal.approved_by, "revision": team.revision})
        proposal.status = ProposalStatus.APPLIED
        self.repository.save_proposal(proposal)
        self.repository.save_team(team)
        self._audit_event(team.team_id, "membership_changed", proposal.approved_by,
                          {"proposal_id": proposal_id, "previous_agent_ids": before_ids,
                           "proposed_agent_ids": team.agent_ids, "revision": team.revision})
        return team

    def reject_reorganization(self, proposal_id: str, approver_id: str, reason: str) -> ReorganizationProposal:
        proposal = self.get_reorganization_proposal(proposal_id)
        if proposal.status != ProposalStatus.PROPOSED:
            raise InvalidReorganizationError("reorganization proposal is no longer pending")
        self.governance.authorize_organization_decision(proposal_id, actor_id=approver_id,
            decision="reject_reorganization", initiator_id=proposal.created_by,
            details={"team_id": proposal.team_id, "reason": reason})
        proposal.status = ProposalStatus.REJECTED
        self.repository.save_proposal(proposal)
        team = self.get_team(proposal.team_id)
        self._record_team_event(team, "reorganization_rejected", approver_id,
                                {"proposal_id": proposal_id, "reason": reason})
        return proposal

    def get_team(self, team_id: str) -> Team:
        try:
            return self.repository.get_team(team_id)
        except KeyError as exc:
            raise TeamNotFoundError(str(exc)) from exc

    def get_team_history(self, team_id: str) -> list[TeamLifecycleEvent]:
        return self.get_team(team_id).lifecycle_history

    def get_reorganization_proposal(self, proposal_id: str) -> ReorganizationProposal:
        try:
            return self.repository.get_proposal(proposal_id)
        except KeyError as exc:
            raise InvalidReorganizationError(str(exc)) from exc

    def audit_history(self) -> list[dict]:
        return deepcopy(self._audit)

    def _manual_membership_proposal(self, team: Team, agent_ids: list[str], reason: str) -> ReorganizationProposal:
        requirements = team.requirements
        profiles = self._validate_members_active(agent_ids)
        members, roles = self.builder._assign_responsibilities(profiles, requirements)
        for member in members:
            member.rationale = f"Included in proposed membership change: {reason}"
        before_eval = self.evaluator.evaluate(team, requirements)
        after_team = deepcopy(team)
        after_team.members = members
        after_eval = self.evaluator.evaluate(after_team, requirements)
        return self._make_proposal(team, members, roles, requirements, before_eval, after_eval,
                                   reason, "self_organization_engine", after_eval.skill_coverage)

    def _make_proposal(self, team: Team, members: list[TeamMember], roles: list[TeamRole],
                       requirements: TaskRequirements, before_eval: TeamEvaluation,
                       after_eval: TeamEvaluation, reason: str, created_by: str,
                       coverage: dict[str, float]) -> ReorganizationProposal:
        current_ids, proposed_ids = team.agent_ids, [member.agent_id for member in members]
        improvement = after_eval.overall_score - before_eval.overall_score
        before_floor, after_floor = self._coverage_floor(before_eval), self._coverage_floor(after_eval)
        coverage_repair = before_floor < requirements.minimum_coverage and after_floor > before_floor
        changed = current_ids != proposed_ids
        recommended = changed and (improvement >= self.policy.minimum_reorganization_improvement or coverage_repair)
        no_change = None if recommended else ("composition unchanged" if not changed else
                     f"improvement {improvement:.3f} is below policy threshold {self.policy.minimum_reorganization_improvement:.3f}")
        proposal = ReorganizationProposal(str(uuid4()), team.team_id, reason, current_ids, proposed_ids,
            deepcopy(members), deepcopy(requirements), deepcopy(before_eval), deepcopy(after_eval),
            improvement, recommended, created_by, utc_now(), no_change_reason=no_change)
        self.repository.save_proposal(proposal)
        return proposal

    def _save_proposal_event(self, team: Team, proposal: ReorganizationProposal) -> None:
        self._record_team_event(team, "reorganization_proposed", proposal.created_by,
            {"proposal_id": proposal.proposal_id, "reason": proposal.reason,
             "previous_agent_ids": proposal.previous_agent_ids,
             "proposed_agent_ids": proposal.proposed_agent_ids,
             "before": proposal.evaluation_before.to_dict(), "after": proposal.evaluation_after.to_dict(),
             "improvement": proposal.improvement, "recommended": proposal.recommended,
             "no_change_reason": proposal.no_change_reason})
        self.repository.save_team(team)
        self._audit_event(team.team_id, "reorganization_proposed", proposal.created_by,
                          {"proposal_id": proposal.proposal_id, "reason": proposal.reason,
                           "recommended": proposal.recommended, "improvement": proposal.improvement})

    def _factory_recommendations(self, requirements: TaskRequirements,
                                 evaluation: TeamEvaluation) -> list[AgentCreationRecommendation]:
        if not self.policy.recommend_agent_creation:
            return []
        recommendations: list[AgentCreationRecommendation] = []
        seen: set[str] = set()
        gaps = [item for item in evaluation.missing_requirements if item.startswith(("skill:", "capability:"))]
        for gap in gaps:
            kind, name = gap.split(":", 1)
            if name in seen:
                continue
            seen.add(name)
            coverage = (evaluation.skill_coverage if kind == "skill" else evaluation.capability_coverage).get(name, 0.0)
            levels = requirements.required_skills if kind == "skill" else requirements.required_capabilities
            proficiency = levels.get(name, .6)
            deficit = proficiency * (1 - coverage)
            if deficit < self.policy.factory_gap_threshold:
                continue
            recommendation = AgentCreationRecommendation(gap, name, proficiency,
                f"Current active pool covers {coverage:.2f} of the required proficiency; a validated specialist may close this gap.")
            dedupe_key = (requirements.task_id, name)
            if dedupe_key in self._factory_requests:
                recommendation.candidate_id = self._factory_requests[dedupe_key]
                recommendation.submitted = True
            allow_submit = (recommendation.candidate_id is None and self.factory is not None and self.policy.auto_submit_factory_requests
                            and bool(requirements.execution_constraints.get("allow_agent_creation", True))
                            and not any(item.submitted for item in recommendations))
            if allow_submit:
                try:
                    request = self._factory_request(name, proficiency, requirements)
                    recommendation.candidate_id = self.factory.create_agent(request)
                    recommendation.submitted = True
                    self._factory_requests[dedupe_key] = recommendation.candidate_id
                except Exception as exc:
                    recommendation.reason += f" Factory request was not submitted: {exc}"
            recommendations.append(recommendation)
        return recommendations

    def _factory_request(self, missing_name: str, proficiency: float, requirements: TaskRequirements) -> AgentCreationRequest:
        aliases = {"research": "research", "analysis": "analysis", "coding": "coding",
                   "planning": "planning", "critique": "critic"}
        template_id = aliases.get(missing_name, "custom")
        template = self.factory.templates.get(template_id)
        skills = {required: max(proficiency, requirements.required_skills.get(required, proficiency))
                  for required in template.required_skill_names}
        if not skills:
            skills = {missing_name: proficiency}
        capabilities = template.expected_capabilities or (missing_name,)
        return AgentCreationRequest(name=f"{missing_name.replace('_', ' ').title()} Specialist",
            role=template_id, description=f"Factory candidate requested to address task capability gap: {missing_name}.",
            required_skills=skills, required_capabilities=capabilities,
            creation_reason=f"Self-organization gap for task {requirements.task_id}.",
            originating_agent_id=requirements.requested_by, template_id=template_id)

    def _validate_members_active(self, agent_ids: list[str]) -> list:
        profiles = []
        for agent_id in agent_ids:
            profile = self.registry.get(agent_id)
            if profile.status.value != "active" or "local_compute" not in profile.permissions:
                raise IneligibleAgentError(f"agent is not operationally eligible: {agent_id}")
            if profile.metadata.get("available", True) is False or profile.metadata.get("availability", "available") != "available":
                raise IneligibleAgentError(f"agent is not available: {agent_id}")
            profiles.append(profile)
        return profiles

    def _evaluation_suitable(self, evaluation: TeamEvaluation, requirements: TaskRequirements) -> bool:
        coverage = self._coverage_floor(evaluation)
        prohibited_missing = any(item.startswith(("tool:", "permission:")) for item in evaluation.missing_requirements)
        return (evaluation.overall_score >= self.policy.minimum_team_score
                and coverage >= requirements.minimum_coverage and not evaluation.conflicts and not prohibited_missing)

    @staticmethod
    def _coverage_floor(evaluation: TeamEvaluation) -> float:
        values = [*evaluation.skill_coverage.values(), *evaluation.capability_coverage.values()]
        return min(values) if values else 1.0

    def _constraints(self, value: FormationConstraints | dict | None) -> FormationConstraints:
        if value is None:
            return FormationConstraints()
        if isinstance(value, FormationConstraints):
            return deepcopy(value)
        if isinstance(value, dict):
            return FormationConstraints(**value)
        raise TypeError("constraints must be FormationConstraints, a dictionary, or None")

    def _transition(self, team: Team, target: TeamStatus, actor_id: str, reason: str,
                    details: dict | None = None) -> Team:
        if target not in TEAM_TRANSITIONS[team.status]:
            raise InvalidTeamStateError(f"invalid team transition: {team.status.value} -> {target.value}")
        event = create_lifecycle_event(team.team_id, team.status, target, actor_id, reason, details)
        team.status = target
        team.lifecycle_history.append(event)
        self.repository.save_team(team)
        self._audit_event(team.team_id, f"state_{target.value.lower()}", actor_id,
                          {"from_status": event.from_status.value, "reason": reason, **(details or {})})
        return team

    def _record_team_event(self, team: Team, action: str, actor_id: str, details: dict) -> None:
        team.lifecycle_history.append(create_lifecycle_event(team.team_id, team.status, team.status,
                                                              actor_id, action, details))
        self.repository.save_team(team)
        self._audit_event(team.team_id, action, actor_id, details)

    def _audit_event(self, subject_id: str, action: str, actor_id: str, details: dict) -> None:
        event = {"event_id": str(uuid4()), "subject_id": subject_id, "action": action,
                 "actor_id": actor_id, "occurred_at": utc_now().isoformat(), "details": deepcopy(details)}
        self._audit.append(event)
        self.governance.record_organization_event(subject_id, action, actor_id=actor_id, details=details)

    @staticmethod
    def _ensure_reorganizable(team: Team) -> None:
        if team.status not in (TeamStatus.ACTIVE, TeamStatus.READY):
            raise InvalidTeamStateError("team must be ACTIVE or READY to change membership")

    @staticmethod
    def _reason(feedback: str | dict | None, default: str) -> str:
        if isinstance(feedback, str):
            return feedback or default
        if isinstance(feedback, dict):
            return str(feedback.get("reason", default))
        return default

    @staticmethod
    def _requester(feedback: str | dict | None) -> str:
        if isinstance(feedback, dict):
            return str(feedback.get("requested_by", "self_organization_engine"))
        return "self_organization_engine"

    @staticmethod
    def _string_tuple(value) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            return (value,)
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("expected a string or list of strings")
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("list values must be non-empty strings")
        return tuple(str(item) for item in value)

    @staticmethod
    def _level_map(value, kind: str) -> dict[str, float]:
        if isinstance(value, str):
            return {value: .6}
        if isinstance(value, dict):
            result = {}
            for name, level in value.items():
                if not isinstance(name, str) or not name.strip() or not isinstance(level, (int, float)) or not 0 < level <= 1:
                    raise ValueError(f"invalid {kind} level for {name}")
                result[name] = float(level)
            return result
        if isinstance(value, (list, tuple, set)):
            return {name: .6 for name in SelfOrganizationEngine._string_tuple(value)}
        if value in (None, ""):
            return {}
        raise ValueError(f"{kind} requirements must be a mapping or list")

    @staticmethod
    def _complexity(value) -> float:
        if value is None:
            return 1.0
        if isinstance(value, str):
            levels = {"low": 1.0, "medium": 3.0, "high": 5.0}
            if value.lower() not in levels:
                raise ValueError("complexity must be low, medium, high, or a number in [1, 5]")
            return levels[value.lower()]
        number = float(value)
        if 0 <= number <= 1:
            number *= 5
        if not 1 <= number <= 5:
            raise ValueError("complexity must be in [1, 5]")
        return number

    @staticmethod
    def _responsibilities(value) -> tuple[TeamRole, ...]:
        if value in (None, ""):
            return ()
        items = [value] if isinstance(value, (str, dict)) else value
        if not isinstance(items, (list, tuple)):
            raise ValueError("subtasks/responsibilities must be a list")
        roles = []
        for index, item in enumerate(items):
            if isinstance(item, str):
                roles.append(TeamRole(item, (item,)))
            elif isinstance(item, dict):
                roles.append(TeamRole(str(item.get("name", f"subtask_{index+1}")),
                    SelfOrganizationEngine._string_tuple(item.get("responsibilities", ())),
                    item.get("preferred_role"),
                    SelfOrganizationEngine._level_map(item.get("required_skills", {}), "skill"),
                    SelfOrganizationEngine._level_map(item.get("required_capabilities", {}), "capability")))
            else:
                raise ValueError("subtask values must be strings or objects")
        return tuple(roles)
