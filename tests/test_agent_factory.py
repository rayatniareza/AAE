from __future__ import annotations

import asyncio
import unittest

from aae.agents.factory import AgentFactory
from aae.agents.factory.builder import BuiltCandidate, ConfigurationDrivenAgent, ConfigurationDrivenBuilder
from aae.agents.factory.exceptions import DuplicateCreationError, InvalidCreationStateError
from aae.agents.factory.models import AgentCreationRequest, AgentCreationState
from aae.agents.factory.templates import TemplateCatalog
from aae.agents.infrastructure import build_infrastructure
from aae.agents.runtime.exceptions import AgentDisabledError
from aae.models import AgentStatus, AgentTask, Mission
from aae.organization.selector import form_team


def research_request(**overrides) -> AgentCreationRequest:
    values = {"name": "Research Specialist", "role": "research",
              "description": "A deterministic research support candidate.",
              "required_skills": {"research": .9},
              "required_capabilities": ("research", "source_synthesis"),
              "permitted_tools": ("search",), "requested_permissions": ("tool:search",),
              "runtime_config": {"output_label": "test-research"},
              "creation_reason": "Unit testing the governed factory.",
              "originating_agent_id": "builder", "template_id": "research"}
    values.update(overrides)
    return AgentCreationRequest(**values)


def factory_for(infra=None, *, builder=None):
    infra = infra or build_infrastructure()
    return infra, AgentFactory(infra.registry, infra.governance, infra.runtime, builder=builder)


class AgentFactoryTests(unittest.TestCase):
    def test_create_template_candidate_test_approve_activate_and_discover(self) -> None:
        infra, factory = factory_for()
        candidate_id = factory.create_agent(research_request())
        record = factory.get_creation_status(candidate_id)
        self.assertEqual(record.state, AgentCreationState.TESTING)
        self.assertEqual(infra.registry.get(candidate_id).status, AgentStatus.TESTING)
        self.assertNotIn(candidate_id, [a.agent_id for a in infra.registry.list_active()])
        with self.assertRaises(AgentDisabledError):
            asyncio.run(infra.runtime.execute(factory.get_runtime_agent(candidate_id), AgentTask("prod-early", "not allowed")))
        evaluation = asyncio.run(factory.evaluate_agent(candidate_id))
        self.assertTrue(evaluation.eligible_for_approval)
        self.assertEqual(evaluation.passed_tasks, 2)
        self.assertEqual(factory.get_creation_status(candidate_id).state, AgentCreationState.PENDING_APPROVAL)
        self.assertEqual(len(infra.registry.get(candidate_id).evaluation_history), 1)
        with self.assertRaises(PermissionError):
            factory.approve_agent(candidate_id, "builder")
        with self.assertRaises(PermissionError):
            factory.approve_agent(candidate_id, "worker")
        factory.approve_agent(candidate_id, "admin")
        self.assertEqual(factory.get_creation_status(candidate_id).state, AgentCreationState.REGISTERED)
        active = factory.activate_agent(candidate_id)
        self.assertEqual(active.status, AgentStatus.ACTIVE)
        self.assertTrue(infra.governance.authorize_tool(active, "search"))
        mission = Mission("factory-search", "find research", {"research": .8})
        self.assertIn(candidate_id, form_team(infra.registry, mission).agent_ids)
        production = asyncio.run(infra.runtime.execute(factory.get_runtime_agent(candidate_id), AgentTask("prod-1", "run after approval")))
        self.assertTrue(production.success)
        self.assertEqual(factory.get_creation_status(candidate_id).state, AgentCreationState.ACTIVE)
        self.assertTrue(any(event.action == "factory_creation_approved" for event in infra.registry.audit_history(candidate_id)))
        self.assertTrue(any(event["action"] == "creation_approved" for event in infra.governance.audit_history()))

    def test_invalid_specification_and_permission_policy_rejected(self) -> None:
        infra, factory = factory_for()
        candidate_id = factory.create_agent(research_request(requested_permissions=("admin",)))
        record = factory.get_creation_status(candidate_id)
        self.assertEqual(record.state, AgentCreationState.REJECTED)
        self.assertIn("permission is not allowed", record.rejection_reason)
        self.assertNotIn(candidate_id, [p.agent_id for p in infra.registry.all()])

    def test_configuration_rejects_executable_runtime_config(self) -> None:
        _, factory = factory_for()
        candidate_id = factory.create_agent(research_request(runtime_config={"shell": "echo unsafe"}))
        record = factory.get_creation_status(candidate_id)
        self.assertEqual(record.state, AgentCreationState.REJECTED)
        self.assertTrue(any("configuration keys" in error for error in record.validation.errors))

    def test_duplicate_request_and_agent_id_rejected(self) -> None:
        _, factory = factory_for()
        request = research_request(agent_id="fixed-research", request_id="request-unique")
        factory.create_agent(request)
        with self.assertRaises(DuplicateCreationError):
            factory.create_agent(research_request(agent_id="other", request_id="request-unique"))
        with self.assertRaises(DuplicateCreationError):
            factory.create_agent(research_request(agent_id="fixed-research", request_id="request-new"))

    def test_failed_runtime_contract_is_failed_and_archived(self) -> None:
        class InvalidOutputAgent(ConfigurationDrivenAgent):
            async def run(self, task, context):
                return {"incorrect": True}

        class InvalidOutputBuilder(ConfigurationDrivenBuilder):
            def build(self, request, template, candidate_id):
                built = super().build(request, template, candidate_id)
                built.runtime_agent = InvalidOutputAgent(candidate_id, request.name, template.template_id, {})
                return built

        infra, factory = factory_for(builder=InvalidOutputBuilder())
        candidate_id = factory.create_agent(research_request())
        result = asyncio.run(factory.evaluate_agent(candidate_id))
        self.assertFalse(result.eligible_for_approval)
        self.assertEqual(factory.get_creation_status(candidate_id).state, AgentCreationState.FAILED)
        self.assertEqual(infra.registry.get(candidate_id).status, AgentStatus.ARCHIVED)
        with self.assertRaises(InvalidCreationStateError):
            factory.activate_agent(candidate_id)

    def test_rejection_is_audited_and_candidate_archived(self) -> None:
        infra, factory = factory_for()
        candidate_id = factory.create_agent(research_request())
        asyncio.run(factory.evaluate_agent(candidate_id))
        record = factory.reject_agent(candidate_id, "admin", "Not needed for this deployment")
        self.assertEqual(record.state, AgentCreationState.REJECTED)
        self.assertEqual(infra.registry.get(candidate_id).status, AgentStatus.ARCHIVED)
        self.assertTrue(any(event["action"] == "creation_rejected" for event in infra.governance.audit_history()))

    def test_template_catalog_includes_all_requested_templates(self) -> None:
        templates = {template.template_id for template in TemplateCatalog().all()}
        self.assertEqual(templates, {"research", "analysis", "coding", "planning", "critic", "custom"})


if __name__ == "__main__":
    unittest.main()
