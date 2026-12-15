import asyncio
import json
import unittest
from datetime import timedelta

from aae.agents.infrastructure import build_infrastructure
from aae.agents.runtime import BaseAgent
from aae.communication import CommunicationPolicy, CommunicationService, MessageHeader, MessagePayload
from aae.models import AgentContext, AgentTask, AgentStatus, AgentProfile, utc_now
from aae.orchestration import TaskOrchestrationEngine, TaskState
from aae.organization.self_organization import SelfOrganizationEngine


class MessagingAgent(BaseAgent):
    async def run(self, task, context):
        self.client = context.communication
        await self.client.send_to_agent("evaluator", {"run": context.run_id})
        return {"sent": True}


class CommunicationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.i = build_infrastructure()
        self.org = SelfOrganizationEngine(self.i.registry, self.i.governance)
        for agent in ("worker", "evaluator", "meta"):
            for grant in ("send", "receive", "team"):
                self.grant(agent, grant)
        self.now = utc_now()
        self.configure()

    def configure(self, **options):
        self.bus = CommunicationService(self.org, CommunicationPolicy(**options), clock=lambda: self.now)
        self.a, self.b, self.c = map(self.bus.client, ("worker", "evaluator", "meta"))

    def grant(self, agent, name, revoke=False):
        self.i.registry.change_permission(agent, "comm:" + name, governance=self.i.governance,
                                          actor="admin", approved=True, revoke=revoke)

    def team(self):
        task = AgentTask("team", "review", required_skills={"research": .55, "testing": .85})
        tid = self.org.form_team(task).team.team_id
        self.org.approve_team(tid, "admin")
        self.org.activate_team(tid)
        return tid

    def test_wire(self):
        for invalid in (object(), (1,), {4: False}, float("nan"), [set()]):
            with self.assertRaises(ValueError):
                MessagePayload(invalid)
        with self.assertRaises(ValueError):
            MessageHeader("worker", schema="v2")
        data = MessagePayload({"z": [True, None, 1, 2.5], "a": "x"})
        self.assertEqual(data.to_json(), '{"data":{"a":"x","z":[true,null,1,2.5]}}')

    async def test_size_and_duplicate(self):
        self.configure(max_bytes=700)
        with self.assertRaises(ValueError):
            await self.a.send_to_agent("meta", "x" * 800)
        msg = await self.a.send_to_agent("meta", {"x": 1})
        msg.payload.data["x"] = 2
        with self.assertRaises(ValueError):
            await self.a.send_message(msg)
        self.assertEqual([m.payload.data for m in await self.c.receive_messages(2)], [{"x": 1}])

    async def test_order_and_ack(self):
        for n in (1, 2, 2, 0):
            await self.a.send_to_agent("meta", n, priority=n)
        ordered = self.c.get_agent_inbox()
        self.assertEqual([m.payload.data for m in ordered], [2, 2, 1, 0])
        self.assertEqual(ordered, await self.c.receive_messages(4))
        mid = ordered[0].message_id
        self.c.acknowledge(mid)
        self.assertEqual(self.a.get_delivery_status(mid)[0].status, "acknowledged")
        with self.assertRaises(PermissionError):
            self.c.acknowledge(mid)

    async def test_capacity_expiry(self):
        self.configure(capacity=1)
        first = await self.a.send_to_agent("meta", 1, ttl=1)
        blocked = await self.a.send_to_agent("meta", 2)
        self.assertEqual(self.a.get_delivery_status(blocked.message_id)[0].status, "queue_full")
        self.now += timedelta(seconds=2)
        self.assertFalse(await self.c.receive_messages())
        self.assertEqual(self.a.get_delivery_status(first.message_id)[0].status, "expired")

    async def test_retry(self):
        self.configure(capacity=1, retries=1, retry_delay=0)
        await self.a.send_to_agent("meta", 1)
        send = asyncio.create_task(self.a.send_to_agent("meta", 2))
        await asyncio.sleep(0)
        await self.c.receive_messages()
        msg = await send
        self.assertEqual(self.a.get_delivery_status(msg.message_id)[0].attempts, 2)
        self.assertEqual((await self.c.receive_messages())[0].payload.data, 2)

    async def test_shutdown(self):
        pending = asyncio.create_task(self.b.receive_messages(timeout=10))
        await asyncio.sleep(0)
        await self.bus.shutdown()
        self.assertEqual(await asyncio.wait_for(pending, 1), [])
        with self.assertRaises(RuntimeError):
            await self.a.send_to_agent("meta", {})

    async def test_ineligible(self):
        self.i.registry.deactivate("evaluator", actor="admin")
        self.i.registry.archive("meta", actor="admin")
        self.i.registry.register(AgentProfile("test", "Test", "test", {"x": 1}, status=AgentStatus.TESTING))
        self.grant("test", "receive")
        for agent in ("unknown", "evaluator", "meta", "test", "memory"):
            with self.assertRaises(PermissionError):
                await self.a.send_to_agent(agent, {})
        with self.assertRaises(PermissionError):
            await self.bus.client("builder").send_to_agent("worker", {})

    async def test_access_and_audit(self):
        msg = await self.a.send_to_agent("evaluator", {"secret": "sensitive"})
        await self.b.receive_messages()
        with self.assertRaises(PermissionError):
            self.c.get_message(msg.message_id)
        with self.assertRaises(PermissionError):
            self.c.get_conversation(msg.header.conversation_id)
        with self.assertRaises(PermissionError):
            await self.c.send_message(msg)
        with self.assertRaises(TypeError):
            self.c.get_agent_inbox("worker")
        with self.assertRaises(PermissionError):
            await self.a.send_to_agent("meta", {}, message_type="control")
        audit = json.dumps(self.i.governance.audit_history())
        self.assertNotIn("sensitive", audit)
        self.assertIn("communication_authorization_rejected", audit)

    async def test_team_change(self):
        tid = self.team()
        with self.assertRaises(PermissionError):
            await self.c.send_to_team(tid, {})
        with self.assertRaises(PermissionError):
            await self.a.send_to_agent("meta", {}, team_id=tid)
        await self.a.send_to_team(tid, "one")
        self.assertEqual((await self.b.receive_messages())[0].payload.data, "one")
        await self.a.send_to_team(tid, "two")
        revised = AgentTask("new", "code", required_skills={"coding": .8})
        proposal = self.org.reorganize_team(tid, revised, "coding only")
        self.org.approve_reorganization(proposal.proposal_id, "admin")
        self.org.apply_reorganization(proposal.proposal_id)
        self.assertFalse(await self.b.receive_messages())

    async def test_broadcast(self):
        self.configure(broadcast_targets=frozenset({"meta"}))
        with self.assertRaises(PermissionError):
            await self.a.broadcast({})
        self.grant("worker", "broadcast")
        await self.a.broadcast("notice")
        self.assertFalse(await self.b.receive_messages())
        self.assertTrue(await self.c.receive_messages())

    async def test_revocation(self):
        msg = await self.a.send_to_agent("meta", "queued")
        self.grant("meta", "receive", True)
        with self.assertRaises(PermissionError):
            await self.c.receive_messages()
        self.assertEqual(self.a.get_delivery_status(msg.message_id)[0].status, "authorization_rejected")
        self.grant("meta", "receive")
        self.assertFalse(self.c.get_agent_inbox())

    async def test_request(self):
        pending = asyncio.create_task(self.a.request("meta", "question", 2, provenance={"origin": "a"}))
        question, = await self.c.receive_messages(timeout=1)
        with self.assertRaises(PermissionError):
            await self.b.respond(question.message_id, "no")
        await self.c.respond(question.message_id, "yes")
        with self.assertRaises(ValueError):
            await self.c.respond(question.message_id, "again")
        answer = await pending
        self.assertEqual(answer.header.reply_to, question.message_id)
        self.assertEqual(answer.header.correlation_id, question.header.correlation_id)
        self.assertEqual(answer.header.provenance, question.header.provenance)
        self.assertEqual(len(self.a.get_conversation(answer.header.conversation_id).messages), 2)

    async def test_timeout_unknown_and_late(self):
        with self.assertRaises(TimeoutError):
            await self.a.request("meta", "question", .01, message_id="late")
        for mid in ("unknown", "late"):
            with self.assertRaises(ValueError):
                await self.c.respond(mid, {})
        self.assertFalse(self.c.get_agent_inbox())

    async def test_duplicate_request_preserves_queued_message(self):
        first = await self.a.send_to_agent("meta", "original")
        with self.assertRaises(ValueError):
            await self.b.request("meta", "duplicate", 1, message_id=first.message_id)
        self.assertEqual(await self.c.receive_messages(), [first])

    async def test_shutdown_fails_pending_request(self):
        pending = asyncio.create_task(self.a.request("meta", "question", 5))
        question, = await self.c.receive_messages(timeout=1)
        await self.bus.shutdown()
        with self.assertRaises(RuntimeError):
            await pending
        with self.assertRaises(ValueError):
            await self.c.respond(question.message_id, "late")

    async def test_restricted_requires_both_grants(self):
        self.grant("worker", "restricted")
        with self.assertRaises(PermissionError):
            await self.a.send_to_agent("meta", {}, message_type="control")
        self.grant("meta", "restricted")
        await self.a.send_to_agent("meta", {"grant": "comm:broadcast"}, message_type="control")
        self.assertTrue(await self.c.receive_messages())
        self.assertNotIn("comm:broadcast", self.i.governance.permissions_for("meta"))
        with self.assertRaises(PermissionError):
            self.i.registry.change_permission("meta", "comm:broadcast", governance=self.i.governance,
                                              actor="meta", approved=True)

    async def test_retry_rechecks_sender(self):
        self.configure(capacity=1, retries=1, retry_delay=0)
        await self.b.send_to_agent("meta", "first")
        pending = asyncio.create_task(self.a.send_to_agent("meta", "second"))
        await asyncio.sleep(0)
        self.grant("worker", "send", True)
        await self.c.receive_messages()
        msg = await pending
        self.assertFalse(self.c.get_agent_inbox())
        self.assertEqual(self.bus.store.receipts(msg.message_id)["meta"].status, "authorization_rejected")

    async def test_runtime_scope(self):
        self.i.runtime.communication = self.bus
        agent = MessagingAgent("worker", "Worker")
        task = AgentTask("run", "send")
        denied = await self.i.runtime.execute(agent, task, AgentContext("run", "worker"))
        self.assertFalse(denied.success)
        self.assertTrue((await self.i.runtime.execute(agent, task)).success)
        self.assertEqual((await self.b.receive_messages())[0].payload.data, {"run": "run"})
        with self.assertRaises(PermissionError):
            await agent.client.send_to_agent("meta", {})

    async def test_orchestration(self):
        tid = self.team()

        async def notify(task_id, *, agent_id, node_id, team_id, execution_id):
            await self.bus.client(agent_id).send_to_agent("evaluator", {"step": node_id},
                message_type="step_completed", task_id=task_id, execution_id=execution_id)

        engine = TaskOrchestrationEngine(self.i.runtime, self.i.registry, self.i.governance,
                                         self.org, self.i.agents, on_step_completed=notify)
        engine.submit_task(AgentTask("job", "research", required_skills={"research": .55}), {"team_id": tid})
        engine.plan_task("job")
        engine.approve_task("job", "admin")
        result = await engine.execute_task("job")
        self.assertEqual(result.state, TaskState.COMPLETED)
        msg, = await self.b.receive_messages()
        self.assertEqual(msg.header.task_id, "job")
        self.assertEqual(msg.header.execution_id, result.step_results["job"][0]["task_id"])
