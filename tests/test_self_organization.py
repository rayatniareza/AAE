from __future__ import annotations

import asyncio
import unittest

from aae.agents.factory import AgentFactory
from aae.agents.factory.models import AgentCreationState
from aae.agents.infrastructure import build_infrastructure
from aae.models import AgentProfile, AgentStatus, AgentTask, Mission
from aae.organization.selector import form_team as selector_form_team
from aae.organization.self_organization import FormationConstraints, SelfOrganizationEngine, SelfOrganizationPolicy
from aae.organization.self_organization.exceptions import (IneligibleAgentError,
    InvalidReorganizationError, InvalidTeamStateError)
from aae.organization.self_organization.models import ProposalStatus, TeamStatus


class SelfOrganizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.infra = build_infrastructure()
        self.engine = SelfOrganizationEngine(self.infra.registry, self.infra.governance)

    def task(self, task_id="task", skills=None, **input_data):
        return AgentTask(task_id, "Complete a structured local task", input_data,
                         skills or {"coding": .75})

    def test_analysis_reads_structured_requirements(self) -> None:
        task = AgentTask("analysis-task", "Review a research proposal",
            {"required_capabilities": {"source_synthesis": .8},
             "complexity": "high", "expected_deliverables": ["review", "risk log"],
             "subtasks": [{"name": "review sources", "preferred_role": "evaluator"}],
             "required_tools": ["search"], "resource_budget": 2.5,
             "maximum_team_size": 3, "requested_by": "research"},
            {"research": .7})
        requirements = self.engine.analyze_task(task)
        self.assertEqual(requirements.required_skills, {"research": .7})
        self.assertEqual(requirements.required_capabilities, {"source_synthesis": .8})
        self.assertEqual(requirements.complexity, 5)
        self.assertEqual(requirements.expected_deliverables, ("review", "risk log"))
        self.assertEqual(requirements.required_tools, ("search",))
        self.assertEqual(requirements.resource_budget, 2.5)
        self.assertEqual(requirements.requested_by, "research")
        self.assertTrue(any(event["action"] == "organization_task_analyzed" for event in self.infra.governance.audit_history()))

    def test_single_agent_and_multi_agent_formation_rationale(self) -> None:
        single = self.engine.form_team(self.task("single", {"coding": .75}))
        self.assertTrue(single.suitable)
        self.assertEqual(single.team.agent_ids, ["builder"])
        self.assertTrue(single.rationale)
        multi = self.engine.form_team(self.task("multi", {"coding": .75, "testing": .8}))
        self.assertTrue(multi.suitable)
        self.assertEqual(set(multi.team.agent_ids), {"builder", "evaluator"})
        self.assertGreaterEqual(multi.evaluation.dimension_scores["capability_coverage"], 0)

    def test_ineligible_testing_disabled_archived_and_unavailable_agents_excluded(self) -> None:
        for aid, status, available in (("test-only", AgentStatus.TESTING, True),
                                       ("disabled-only", AgentStatus.DISABLED, True),
                                       ("archived-only", AgentStatus.ARCHIVED, True),
                                       ("busy-only", AgentStatus.ACTIVE, False)):
            self.infra.registry.register(AgentProfile(aid, aid, "coder", {"coding": 1.0},
                permissions=frozenset({"local_compute"}), status=status,
                metadata={"available": available}))
        formed = self.engine.form_team(self.task("eligible", {"coding": .8}))
        self.assertTrue(formed.suitable)
        self.assertEqual(formed.team.agent_ids, ["builder"])

    def test_proficiency_cost_and_team_size_constraints(self) -> None:
        formed = self.engine.form_team(self.task("constrained", {"coding": .7, "testing": .7}),
                                       FormationConstraints(max_team_size=1, max_cost=.2, minimum_coverage=.5))
        self.assertLessEqual(len(formed.team.members), 1)
        self.assertLessEqual(formed.evaluation.expected_cost, .2)
        self.assertTrue(formed.evaluation.skill_coverage)

    def test_required_tool_permission_is_enforced(self) -> None:
        formed = self.engine.form_team(self.task("tool-task", {"research": .5}, required_tools=["search"]))
        self.assertFalse(formed.suitable)
        self.assertIn("tool:search", formed.evaluation.missing_requirements)
        custom = AgentProfile("searcher", "Search Specialist", "research", {"research": .9},
            permissions=frozenset({"local_compute", "tool:search"}), tools=("search",))
        self.infra.registry.register(custom)
        self.infra.governance.register_profile(custom)
        authorized_engine = SelfOrganizationEngine(self.infra.registry, self.infra.governance)
        valid = authorized_engine.form_team(self.task("authorized-tool-task", {"research": .5},
                                                     required_tools=["search"]))
        self.assertTrue(valid.suitable)
        self.assertIn("searcher", valid.team.agent_ids)

    def test_evaluation_reports_missing_capability_and_recommendation(self) -> None:
        task = AgentTask("missing", "Do specialized planning", {"required_capabilities": {"novel_planning": .9}},
                         {"novel_planning": .9})
        formed = self.engine.form_team(task)
        self.assertIn("capability:novel_planning", formed.evaluation.missing_requirements)
        self.assertTrue(formed.recommendations)
        self.assertFalse(formed.recommendations[0].submitted)
        self.assertEqual(formed.team.status, TeamStatus.REJECTED)

    def test_team_approval_required_before_activation(self) -> None:
        formed = self.engine.form_team(self.task("approve", {"coding": .75}))
        with self.assertRaises(InvalidTeamStateError):
            self.engine.activate_team(formed.team.team_id)
        with self.assertRaises(PermissionError):
            self.engine.approve_team(formed.team.team_id, "worker")
        with self.assertRaises(PermissionError):
            self.engine.approve_team(formed.team.team_id, "self_organization_engine")
        approved = self.engine.approve_team(formed.team.team_id, "admin")
        self.assertEqual(approved.status, TeamStatus.APPROVED)
        active = self.engine.activate_team(formed.team.team_id)
        self.assertEqual(active.status, TeamStatus.ACTIVE)

    def test_reorganization_proposal_replacement_requires_approval_and_records_history(self) -> None:
        formed = self.engine.form_team(self.task("code-work", {"coding": .75}))
        self.engine.approve_team(formed.team.team_id, "admin")
        self.engine.activate_team(formed.team.team_id)
        changed_task = self.task("research-work", {"research": .5, "analysis": .4})
        proposal = self.engine.reorganize_team(formed.team.team_id, changed_task, "requirements changed")
        self.assertTrue(proposal.recommended)
        self.assertNotEqual(proposal.previous_agent_ids, proposal.proposed_agent_ids)
        with self.assertRaises(PermissionError):
            self.engine.approve_reorganization(proposal.proposal_id, "worker")
        with self.assertRaises(InvalidReorganizationError):
            self.engine.apply_reorganization(proposal.proposal_id)
        self.engine.approve_reorganization(proposal.proposal_id, "admin")
        updated = self.engine.apply_reorganization(proposal.proposal_id)
        self.assertEqual(updated.status, TeamStatus.ACTIVE)
        self.assertEqual(updated.revision, 2)
        self.assertEqual(updated.reorganization_history, [proposal.proposal_id])
        self.assertIn("worker", updated.agent_ids)
        self.assertTrue(any(event.reason == "reorganization_proposed" for event in self.engine.get_team_history(formed.team.team_id)))

    def test_manual_add_and_remove_are_proposals_not_implicit_permission_changes(self) -> None:
        engine = SelfOrganizationEngine(self.infra.registry, self.infra.governance,
            policy=SelfOrganizationPolicy(minimum_reorganization_improvement=.001,
                                          evaluation_weights={"skill_proficiency": 1.0}))
        formed = engine.form_team(self.task("coding-only", {"coding": .9}))
        engine.approve_team(formed.team.team_id, "admin")
        engine.activate_team(formed.team.team_id)
        specialist = AgentProfile("coding-specialist", "Coding Specialist", "developer", {"coding": .95},
                                  quality=.9, reliability=.95, cost=.1,
                                  permissions=frozenset({"local_compute"}))
        self.infra.registry.register(specialist)
        self.infra.governance.register_profile(specialist)
        proposal = engine.add_member(formed.team.team_id, "coding-specialist", "increase coding proficiency")
        self.assertEqual(proposal.status, ProposalStatus.PROPOSED)
        self.assertEqual(engine.get_team(formed.team.team_id).agent_ids, ["builder"])
        self.assertFalse(set(self.infra.governance.permissions_for("worker")) - {"local_compute"})
        engine.approve_reorganization(proposal.proposal_id, "admin")
        engine.apply_reorganization(proposal.proposal_id)
        remove = engine.remove_member(formed.team.team_id, "coding-specialist", "implementation work completed")
        self.assertEqual(remove.previous_agent_ids, ["builder", "coding-specialist"])

    def test_factory_recommendation_uses_factory_approval_flow_then_reforms(self) -> None:
        factory = AgentFactory(self.infra.registry, self.infra.governance, self.infra.runtime)
        policy = SelfOrganizationPolicy(auto_submit_factory_requests=True, factory_gap_threshold=.2)
        engine = SelfOrganizationEngine(self.infra.registry, self.infra.governance, policy=policy, factory=factory)
        task = AgentTask("planning-gap", "Plan a work sequence",
                         {"required_capabilities": {"planning": .9}}, {"planning": .9})
        first = engine.form_team(task)
        recommendation = next(item for item in first.recommendations if item.skill == "planning")
        self.assertTrue(recommendation.submitted)
        self.assertEqual(factory.get_creation_status(recommendation.candidate_id).state, AgentCreationState.TESTING)
        self.assertNotIn(recommendation.candidate_id, first.team.agent_ids)
        evaluation = asyncio.run(factory.evaluate_agent(recommendation.candidate_id))
        self.assertTrue(evaluation.eligible_for_approval)
        factory.approve_agent(recommendation.candidate_id, "admin")
        factory.activate_agent(recommendation.candidate_id)
        second = engine.form_team(task)
        self.assertIn(recommendation.candidate_id, second.team.agent_ids)

    def test_selector_legacy_interface_still_returns_team_plan(self) -> None:
        mission = Mission("legacy-selector", "code", {"coding": .7})
        result = selector_form_team(self.infra.registry, mission, max_agents=2)
        self.assertEqual(result.mission_id, mission.mission_id)
        self.assertIn("builder", result.agent_ids)


if __name__ == "__main__":
    unittest.main()
