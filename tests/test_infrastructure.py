from __future__ import annotations

import asyncio
import json
import unittest

from aae.agents.governance import GovernanceManager
from aae.agents.infrastructure import build_infrastructure
from aae.agents.registry import AgentRegistry
from aae.agents.runtime.executor import AgentRuntime
from aae.agents.runtime.base import BaseAgent
from aae.agents.runtime.exceptions import AgentDisabledError, InvalidTransitionError
from aae.agents.runtime.lifecycle import LifecycleManager
from aae.models import AgentContext, AgentProfile, AgentStatus, AgentTask, Mission
from aae.organization.selector import form_team


def profile(agent_id: str = "unit") -> AgentProfile:
    return AgentProfile(agent_id, "Unit Agent", "worker", {"research": .8}, permissions=frozenset({"local_compute"}))


class StubAgent(BaseAgent):
    def __init__(self, agent_id: str = "unit", *, error: Exception | None = None, delay: float = 0) -> None:
        super().__init__(agent_id, "Unit Agent")
        self.error, self.delay, self.initialized = error, delay, False
        self.last_context: AgentContext | None = None

    async def initialize(self, context: AgentContext) -> None:
        self.initialized = True

    async def run(self, task: AgentTask, context: AgentContext) -> object:
        self.last_context = context
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return {"answer": task.input.get("question", "ok")}


class RuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = AgentRegistry()
        self.registry.register(profile())
        governance = GovernanceManager(self.registry)
        governance.register_profile(self.registry.get("unit"))
        self.runtime = AgentRuntime(self.registry, governance)

    def test_initialization_execution_lifecycle_and_serialization(self) -> None:
        agent = StubAgent()
        result = asyncio.run(self.runtime.execute(agent, AgentTask("t1", "answer", {"question": "42"})))
        self.assertTrue(agent.initialized)
        self.assertTrue(result.success)
        self.assertEqual(result.output["answer"], "42")
        self.assertEqual(agent.status, AgentStatus.COMPLETED)
        json.dumps(result.to_dict())
        self.assertEqual([e.to_status for e in self.runtime.lifecycle.history("unit")],
                         [AgentStatus.INITIALIZED, AgentStatus.READY, AgentStatus.RUNNING, AgentStatus.COMPLETED])

    def test_invalid_lifecycle_transition(self) -> None:
        agent = StubAgent()
        with self.assertRaises(InvalidTransitionError):
            LifecycleManager().transition(agent, AgentStatus.RUNNING)

    def test_exception_and_timeout_return_structured_failures(self) -> None:
        failed = asyncio.run(self.runtime.execute(StubAgent(error=ValueError("bad input")), AgentTask("bad", "fail")))
        self.assertFalse(failed.success)
        self.assertEqual(failed.error_type, "ValueError")
        timed_out = asyncio.run(self.runtime.execute(StubAgent(delay=.05), AgentTask("slow", "wait", timeout_seconds=.001)))
        self.assertFalse(timed_out.success)
        self.assertEqual(timed_out.error_type, "AgentExecutionTimeout")

    def test_execution_context_cannot_widen_permissions(self) -> None:
        agent = StubAgent()
        context = AgentContext("run", "unit", permissions=frozenset({"tool:admin", "local_compute"}))
        result = asyncio.run(self.runtime.execute(agent, AgentTask("t", "run"), context))
        self.assertTrue(result.success)
        self.assertEqual(agent.last_context.permissions, frozenset({"local_compute"}))

    def test_disabled_agent_rejected(self) -> None:
        self.registry.deactivate("unit", actor="test", reason="test")
        with self.assertRaises(AgentDisabledError):
            asyncio.run(self.runtime.execute(StubAgent(), AgentTask("t", "run")))


class RegistryTests(unittest.TestCase):
    def test_register_duplicate_search_update_version_lifecycle_archive(self) -> None:
        registry = AgentRegistry()
        registry.register(profile())
        with self.assertRaises(ValueError):
            registry.register(profile())
        self.assertEqual(registry.get("unit").agent_id, "unit")
        self.assertEqual([a.agent_id for a in registry.search(skills=["research"])], ["unit"])
        updated = registry.update_metadata("unit", {"description": "updated"}, actor="test")
        self.assertEqual(updated.description, "updated")
        self.assertEqual(registry.bump_version("unit").version_history, [1, 2])
        registry.deactivate("unit", actor="test")
        self.assertEqual(registry.list_by_status(AgentStatus.DISABLED)[0].agent_id, "unit")
        registry.activate("unit", actor="admin", validation_approved=True)
        registry.archive("unit", actor="admin", reason="retired")
        self.assertEqual(registry.list_by_status(AgentStatus.ARCHIVED)[0].agent_id, "unit")
        self.assertGreaterEqual(len(registry.audit_history("unit")), 6)
        with self.assertRaises(ValueError):
            registry.update_metadata("unit", {"permissions": {"admin"}})

    def test_testing_agent_needs_explicit_validation(self) -> None:
        registry = AgentRegistry()
        pending = profile("pending")
        pending.status = AgentStatus.TESTING
        registry.register(pending)
        with self.assertRaises(PermissionError):
            registry.activate("pending", actor="operator")
        registry.activate("pending", actor="operator", validation_approved=True)
        self.assertEqual(registry.get("pending").status, AgentStatus.ACTIVE)


class GovernanceTests(unittest.TestCase):
    def test_tool_access_self_grant_and_audit(self) -> None:
        governance, agent = GovernanceManager(), profile()
        agent.tools = ("search",)
        governance.register_profile(agent)
        self.assertFalse(governance.authorize_tool(agent, "search"))
        with self.assertRaises(PermissionError):
            governance.grant(agent, "tool:search", actor_id=agent.agent_id, approved=True)
        with self.assertRaises(PermissionError):
            governance.grant(agent, "tool:search", actor_id="untrusted-agent", approved=True)
        governance.grant(agent, "tool:search", actor_id="governance", approved=True)
        self.assertTrue(governance.authorize_tool(agent, "search"))
        self.assertFalse(governance.authorize_tool(agent, "shell"))
        self.assertTrue(any(event["action"] == "permission_denied" for event in governance.audit_history()))

    def test_registry_permission_change_is_approved_audited_and_revocable(self) -> None:
        registry, governance = AgentRegistry(), GovernanceManager(authorized_approvers=("security",))
        agent = profile()
        agent.tools = ("search",)
        registry.register(agent)
        governance.register_profile(agent)
        with self.assertRaises(PermissionError):
            registry.change_permission("unit", "tool:search", governance=governance, actor="unit", approved=True)
        registry.change_permission("unit", "tool:search", governance=governance, actor="security", approved=True)
        self.assertIn("tool:search", registry.get("unit").permissions)
        self.assertTrue(governance.authorize_tool(registry.get("unit"), "search"))
        registry.change_permission("unit", "tool:search", governance=governance, actor="security", approved=True, revoke=True)
        self.assertFalse(governance.authorize_tool(registry.get("unit"), "search"))


class IntegrationTests(unittest.TestCase):
    def test_five_agents_runtime_registry_and_selector_integration(self) -> None:
        infra = build_infrastructure()
        self.assertEqual({a.agent_id for a in infra.registry.all()}, {"meta", "builder", "worker", "memory", "evaluator"})
        mission = Mission("mission", "research", {"research": .7, "analysis": .3})
        plan = form_team(infra.registry, mission)
        self.assertTrue(plan.agent_ids)
        worker_result = asyncio.run(infra.runtime.execute(infra.agents["worker"], AgentTask("worker-task", "research locally")))
        evaluator_result = asyncio.run(infra.runtime.execute(infra.agents["evaluator"], AgentTask("eval-task", "evaluate independently")))
        self.assertTrue(worker_result.success and evaluator_result.success)
        self.assertEqual(len(infra.runtime.lifecycle.history("worker")), 4)
        self.assertEqual(len(infra.runtime.lifecycle.history("evaluator")), 4)


if __name__ == "__main__":
    unittest.main()
