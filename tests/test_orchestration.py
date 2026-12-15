import asyncio
import unittest

from aae.agents.infrastructure import build_infrastructure
from aae.models import AgentTask
from aae.organization.self_organization import SelfOrganizationEngine
from aae.orchestration import TaskExecutionPolicy, TaskOrchestrationEngine, TaskState
from aae.orchestration.exceptions import InvalidTaskStateError, PlanningError, TeamNotReadyError
from aae.agents.roles import DemonstrationAgent


class FlakyAgent(DemonstrationAgent):
    def __init__(self, agent_id, name):
        super().__init__(agent_id, name); self.calls=0
    async def run(self, task, context):
        self.calls += 1
        if self.calls == 1: raise RuntimeError("transient")
        return {"agent": "recovered"}


class SlowAgent(DemonstrationAgent):
    async def run(self, task, context):
        await asyncio.sleep(.05)
        return {"agent": "late"}


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.infra = build_infrastructure()
        self.organization = SelfOrganizationEngine(self.infra.registry, self.infra.governance)
        self.orchestrator = TaskOrchestrationEngine(self.infra.runtime, self.infra.registry,
            self.infra.governance, self.organization, self.infra.agents)

    def active_team(self, task):
        requirements_task=TaskOrchestrationEngine._team_requirements_task(task)
        formed = self.organization.form_team(requirements_task)
        self.assertTrue(formed.suitable, formed.evaluation.missing_requirements)
        self.organization.approve_team(formed.team.team_id, "admin")
        return self.organization.activate_team(formed.team.team_id)

    def test_submit_plan_approve_and_execute_dependency_graph(self):
        task = AgentTask("orch-1", "Research then verify", {"steps": [
            {"id": "research", "description": "Research", "required_skills": {"research": .4}, "expected_output": {"agent": "string"}},
            {"id": "verify", "description": "Verify", "depends_on": ["research"], "required_skills": {"testing": .5}, "input": {"question": "verify"}},
            {"id": "parallel", "description": "Analyze", "required_skills": {"analysis": .4}}]}, timeout_seconds=2)
        team = self.active_team(task)
        self.orchestrator.submit_task(task, {"team_id": team.team_id, "requested_by": "client"})
        plan = self.orchestrator.plan_task(task.task_id)
        self.assertEqual([["parallel", "research"], ["verify"]], plan.parallel_groups)
        with self.assertRaises(PermissionError): self.orchestrator.approve_task(task.task_id, "intruder")
        self.orchestrator.approve_task(task.task_id, "admin")
        result = asyncio.run(self.orchestrator.execute_task(task.task_id))
        self.assertEqual(TaskState.COMPLETED, result.state)
        self.assertEqual({"research", "parallel", "verify"}, set(result.outputs))
        self.assertEqual(TaskState.COMPLETED, self.orchestrator.get_task_status(task.task_id).state)
        self.assertIn("agent_dispatched", [e["action"] for e in self.orchestrator.get_execution_history(task.task_id)])

    def test_cyclic_and_unresolved_dependencies_rejected(self):
        task = AgentTask("orch-cycle", "Cycle", {"steps": [
            {"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]}]})
        self.orchestrator.submit_task(task, {"team_id": "unused"})
        with self.assertRaises(PlanningError): self.orchestrator.plan_task(task.task_id)
        self.assertEqual(TaskState.FAILED, self.orchestrator.get_task_status(task.task_id).state)

    def test_auto_formed_team_is_blocked_until_external_governance_activation(self):
        task = AgentTask("orch-auto", "Research", {}, {"research": .3})
        self.orchestrator.submit_task(task)
        self.orchestrator.plan_task(task.task_id)
        with self.assertRaises(TeamNotReadyError): self.orchestrator.approve_task(task.task_id, "admin")
        self.assertTrue(self.orchestrator.get_blocking_reasons(task.task_id))
        team_id=self.orchestrator.get_task_status(task.task_id).team_id
        self.organization.approve_team(team_id,"admin")
        self.organization.activate_team(team_id)
        self.orchestrator.approve_task(task.task_id,"admin")
        self.assertEqual(TaskState.APPROVED,self.orchestrator.get_task_status(task.task_id).state)

    def test_execution_requires_approval_and_control_is_audited(self):
        task = AgentTask("orch-ctl", "Research", {}, {"research": .3})
        team=self.active_team(task)
        self.orchestrator.submit_task(task,{"team_id":team.team_id,"requested_by":"client"})
        self.orchestrator.plan_task(task.task_id)
        with self.assertRaises(InvalidTaskStateError): asyncio.run(self.orchestrator.execute_task(task.task_id))
        self.orchestrator.approve_task(task.task_id,"admin")
        with self.assertRaises(PermissionError): self.orchestrator.cancel_task(task.task_id,"intruder")
        self.orchestrator.cancel_task(task.task_id,"admin")
        self.assertEqual(TaskState.CANCELLED,self.orchestrator.get_task_status(task.task_id).state)

    def test_lifecycle_rejects_duplicate_and_terminal_pause(self):
        task=AgentTask("orch-state","one step",{})
        team=self.active_team(task)
        self.orchestrator.submit_task(task,{"team_id":team.team_id})
        with self.assertRaises(ValueError): self.orchestrator.submit_task(task,{"team_id":team.team_id})
        self.orchestrator.plan_task(task.task_id)
        with self.assertRaises(InvalidTaskStateError): self.orchestrator.pause_task(task.task_id,"admin")

    def test_output_contract_failure_is_not_reported_as_success(self):
        task=AgentTask("orch-contract","one step",{})
        team=self.active_team(task)
        self.orchestrator.submit_task(task,{"team_id":team.team_id,"expected_output":{"missing":"value"}})
        self.orchestrator.plan_task(task.task_id)
        self.orchestrator.approve_task(task.task_id,"admin")
        result=asyncio.run(self.orchestrator.execute_task(task.task_id))
        self.assertEqual(TaskState.FAILED,result.state)
        self.assertTrue(result.errors)

    def test_retry_recovers_transient_runtime_failure(self):
        task=AgentTask("orch-retry","retry task",{}, {"research":.3})
        team=self.active_team(task)
        flaky=FlakyAgent("worker","Worker Agent")
        agents=dict(self.infra.agents); agents["worker"]=flaky
        orchestrator=TaskOrchestrationEngine(self.infra.runtime,self.infra.registry,self.infra.governance,
            self.organization,agents)
        orchestrator.submit_task(task,{"team_id":team.team_id,"requested_by":"client",
            "policy":TaskExecutionPolicy(max_retries=1)})
        orchestrator.plan_task(task.task_id); orchestrator.approve_task(task.task_id,"admin")
        result=asyncio.run(orchestrator.execute_task(task.task_id))
        self.assertEqual(TaskState.COMPLETED,result.state)
        self.assertEqual(2,flaky.calls)
        self.assertIn("retry_scheduled",[e["action"] for e in orchestrator.get_execution_history(task.task_id)])

    def test_step_timeout_is_reported_as_task_timeout(self):
        task=AgentTask("orch-timeout","slow task",{}, {"research":.3},timeout_seconds=.1)
        team=self.active_team(task)
        agents=dict(self.infra.agents); agents["worker"]=SlowAgent("worker","Worker Agent")
        orchestrator=TaskOrchestrationEngine(self.infra.runtime,self.infra.registry,self.infra.governance,
            self.organization,agents)
        orchestrator.submit_task(task,{"team_id":team.team_id,"requested_by":"client",
            "policy":TaskExecutionPolicy(step_timeout_seconds=.01)})
        orchestrator.plan_task(task.task_id); orchestrator.approve_task(task.task_id,"admin")
        result=asyncio.run(orchestrator.execute_task(task.task_id))
        self.assertEqual(TaskState.TIMED_OUT,result.state)


if __name__ == "__main__": unittest.main()
