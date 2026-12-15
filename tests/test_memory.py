import json
import unittest
from datetime import timedelta

from aae.agents.infrastructure import build_infrastructure
from aae.agents.runtime import BaseAgent
from aae.communication import CommunicationService
from aae.memory import (MemoryAccessPolicy as Access, MemoryContent as Content, MemoryIntegration,
                        MemoryMetadata, MemoryPolicy, MemoryQuery, MemoryRetentionPolicy,
                        MemoryService, MemorySource, MemoryState, MemoryTrust, MemoryType)
from aae.models import AgentContext, AgentTask, utc_now
from aae.orchestration import TaskOrchestrationEngine, TaskState
from aae.organization.self_organization import SelfOrganizationEngine
from tests.test_agent_factory import factory_for, research_request


class Probe(BaseAgent):
    async def run(self, task, ctx):
        self.client = ctx.memory
        self.refs = ctx.metadata.get("memory_refs", [])
        if task.input.get("fail"):
            raise RuntimeError("expected failure")
        if "message" in task.input:
            self.saved = ctx.memory.submit_message(task.input["message"])
        else:
            self.saved = ctx.memory.propose_procedure("Check", ["verify"], ["local"])
        return {"refs": [h.record.memory_id for h in ctx.memory.search("alpha")]}


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.i, self.factory = factory_for(build_infrastructure())
        self.org = SelfOrganizationEngine(self.i.registry, self.i.governance, factory=self.factory)
        self.s = MemoryService(self.org)
        for a in ("worker", "evaluator", "meta"):
            for grant in ("memory:read", "memory:write"):
                self.grant(a, grant)
        self.probe = Probe("worker", "Worker")
        self.i.agents["worker"] = self.probe
        self.i.runtime.memory = self.s

    def grant(self, actor, grant, revoke=False):
        self.i.registry.change_permission(actor, grant, governance=self.i.governance,
                                         actor="admin", approved=True, revoke=revoke)

    def episode(self, name="alpha", value=1, **kw):
        return self.s.ingest_agent_experience("worker", Content(name, {
            "fact": {"key": name, "value": value}, "confidence": 1}),
            MemoryMetadata(tags=("test", name)), **kw)

    def candidate(self, name="alpha", value=1, access=Access("ecosystem")):
        r = self.episode(name, value)
        self.assertTrue(self.s.validate_memory(r.memory_id, "governance", ["source-check"]).valid)
        return self.s.extract(r.memory_id, "fact", "admin", access)

    def activate(self, r):
        self.assertTrue(self.s.validate_memory(r.memory_id, "governance", ["audit", "trial"]).valid)
        self.s.approve_memory(r.memory_id, "admin")
        return self.s.activate_memory(r.memory_id, "admin")

    def test_contracts_and_size(self):
        for value in (object(), (1,), float("inf"), {1: "x"}):
            with self.assertRaises(ValueError):
                Content("a", {"v": value})
        with self.assertRaises(ValueError):
            MemorySource("agent", "", "worker")
        with self.assertRaises(ValueError):
            self.episode(value="a" * 70000)
        self.assertEqual(json.loads(self.episode().to_json())["category"], "episodic")

    def test_source_and_duplicates(self):
        r = self.episode(reference="ref")
        self.assertEqual(r.memory_id, self.episode(reference="ref").memory_id)
        with self.assertRaises(ValueError):
            self.episode(value=2, reference="ref")
        self.i.registry.deactivate("worker", actor="admin")
        with self.assertRaises(PermissionError):
            self.episode()
        with self.assertRaises(PermissionError):
            self.s.ingest_agent_experience("unknown", Content("x", {"x": 1}))

    def test_lifecycle_and_independence(self):
        r = self.episode()
        self.assertEqual(r.trust, MemoryTrust.UNVERIFIED)
        self.assertFalse(self.s.search("", "worker"))
        with self.assertRaises(ValueError):
            self.s.extract(r.memory_id, "fact", "admin")
        for action in (self.s.activate_memory, self.s.approve_memory):
            with self.assertRaises(ValueError):
                action(r.memory_id, "admin")
        with self.assertRaises(PermissionError):
            self.s.validate_memory(r.memory_id, "worker", ["self"])
        review = self.s.validate_memory(r.memory_id, "admin")
        self.assertEqual(review.missing_evidence, 1)
        self.assertFalse(review.valid)
        system = self.s.submit_system(Content("x", {"outcome": True}), "system-1", "admin")
        with self.assertRaises(PermissionError):
            self.s.validate_memory(system.memory_id, "admin", ["self"])
        self.s.validate_memory(system.memory_id, "governance", ["test"])
        with self.assertRaises(PermissionError):
            self.s.approve_memory(system.memory_id, "admin")
        with self.assertRaises(PermissionError):
            self.s.approve_memory(system.memory_id, "worker")

    def test_evidence_and_approval_recheck(self):
        first = self.candidate()
        second = self.candidate(value=2)
        for ref in ("confidence:1", "memory:missing@1"):
            self.assertFalse(self.s.validate_memory(second.memory_id, "admin", [ref]).valid)
        self.assertTrue(self.s.validate_memory(second.memory_id, "admin", ["review"]).valid)
        self.activate(first)
        with self.assertRaises(ValueError):
            self.s.approve_memory(second.memory_id, "admin")

    def test_rejected_quarantined(self):
        for fn in (self.s.reject_memory, self.s.quarantine_memory):
            r = self.episode()
            fn(r.memory_id, "admin", "review")
            self.assertFalse(self.s.search("", "worker", {"trusted_only": False}))
            with self.assertRaises(PermissionError):
                self.s.retrieve(r.memory_id, "worker", {"trusted_only": False})

    def test_procedure(self):
        e = self.s.ingest_agent_experience("worker", Content("test", {"procedure": ["check"]}),
                                           MemoryMetadata(constraints=["offline"]))
        self.s.validate_memory(e.memory_id, "admin", ["test"])
        p = self.s.extract(e.memory_id, "procedure", "admin")
        self.assertEqual(p.category, MemoryType.PROCEDURAL)
        self.assertFalse(self.s.validate_memory(p.memory_id, "admin", ["one", "one"]).valid)
        self.assertEqual(self.activate(p).state, MemoryState.ACTIVE)
        self.s.quarantine_memory(e.memory_id, "admin", "withdrawn")
        self.assertFalse(self.s.search("", "worker"))

    def test_duplicate_and_contradiction(self):
        self.activate(self.candidate())
        for value, reason in ((1, "duplicate"), (2, "contradiction")):
            r = self.candidate(value=value)
            result = self.s.validate_memory(r.memory_id, "admin", ["e"])
            self.assertIn(reason, result.contradictions)
            self.assertFalse(result.valid)

    def test_versions_and_audit(self):
        r = self.activate(self.candidate())
        mid = r.memory_id
        for actor, error in (("worker", PermissionError), ("admin", ValueError)):
            with self.assertRaises(error):
                self.s.update_memory(mid, {"trust": "approved"}, actor)
        new = self.s.create_new_version(mid, Content("alpha", {"key": "alpha", "value": 2}), "admin", "correction")
        self.assertEqual(new.version, 2)
        self.assertFalse(self.s.search("", "worker"))
        with self.assertRaises(PermissionError):
            self.s.validate_memory(mid, "admin", ["own-change"])
        self.s.validate_memory(mid, "governance", ["external"])
        self.s.approve_memory(mid, "governance")
        self.s.activate_memory(mid, "governance")
        self.s.deprecate_memory(mid, "admin", "obsolete")
        self.assertFalse(self.s.search("", "worker"))
        self.s.archive_memory(mid, "admin", "retain")
        versions, events = self.s.get_history(mid, "admin")
        self.assertEqual([v.content.data["value"] for v in versions], [1, 2])
        self.assertEqual(versions[1].state, MemoryState.ARCHIVED)
        self.assertTrue(any(e.reason == "correction" for e in events))

    def test_ranking_and_filters(self):
        r = self.activate(self.candidate())
        self.activate(self.candidate("beta", "alpha"))
        hits = self.s.search(MemoryQuery("alpha", tags=("test",), category="semantic",
                            source="agent", agent_id="worker", scope="ecosystem", state="active"), "meta")
        self.assertEqual(len(hits), 2)
        self.assertGreater(hits[0].score, hits[1].score)
        self.assertEqual(hits[0].record.memory_id, r.memory_id)
        self.assertFalse(self.s.search("", "meta", {"tags": ["other"]}))
        hits[0].record.content.data["value"] = "modified"
        self.assertEqual(self.s.retrieve(r.memory_id, "meta").content.data["value"], 1)

    def test_private_role_restricted(self):
        for scope in (Access(), Access("role", "worker"), Access("restricted")):
            r = self.activate(self.candidate(scope.scope, access=scope))
            with self.assertRaises(PermissionError):
                self.s.retrieve(r.memory_id, "meta")
            if scope.scope == "restricted":
                self.grant("worker", "memory:restricted")
            self.assertEqual(self.s.retrieve(r.memory_id, "worker").memory_id, r.memory_id)
        self.assertFalse(self.s.search("", "meta", {"trusted_only": False}))
        self.grant("worker", "memory:read", True)
        with self.assertRaises(PermissionError):
            self.s.search("", "worker")

    def test_team_revalidation_and_ingestion(self):
        tid = self.org.form_team(AgentTask("t", "test", required_skills={"research": .55})).team.team_id
        self.org.approve_team(tid, "admin")
        self.org.activate_team(tid)
        r = self.activate(self.candidate(access=Access("team", tid)))
        self.assertTrue(self.s.retrieve(r.memory_id, "worker"))
        self.assertFalse(self.s.search("", "meta"))
        self.org.complete_team(tid)
        self.assertFalse(self.s.search("", "worker"))
        e = self.org.get_team_history(tid)[0]
        self.assertEqual(self.s.capture_experience(e).provenance.source.reference, e.event_id)

    def test_links_and_cycles(self):
        a = self.activate(self.candidate()).memory_id
        b = self.activate(self.candidate("b", access=Access())).memory_id
        self.s.link_memories(a, b, "supports", "admin")
        self.assertEqual(self.s.get_related_memories(a, "worker")[0].memory_id, b)
        self.assertFalse(self.s.retrieve(a, "meta").relationships)
        with self.assertRaises(ValueError):
            self.s.link_memories(b, a, "supports", "admin")

    def test_retention_and_inert_payload(self):
        now = utc_now()
        self.s = MemoryService(self.org, policy=MemoryPolicy(retention=MemoryRetentionPolicy(1)), clock=lambda: now)
        r = self.activate(self.candidate(value={"grant": "memory:restricted"}))
        self.assertTrue(self.s.retrieve(r.memory_id, "worker"))
        self.assertNotIn("memory:restricted", self.i.governance.permissions_for("worker"))
        now += timedelta(seconds=2)
        self.assertFalse(self.s.search("", "worker"))

    async def test_runtime(self):
        r = self.activate(self.candidate())
        result = await self.i.runtime.execute(self.probe, AgentTask("run", "alpha"))
        self.assertEqual(result.output["refs"], [r.memory_id])
        self.assertEqual(self.s.ingest_execution_result(result).provenance.execution_id, "run")
        with self.assertRaises(PermissionError):
            self.probe.client.search("")
        denied = await self.i.runtime.execute(self.probe, AgentTask("deny", "check"), AgentContext("deny", "worker"))
        self.assertFalse(denied.success)

    async def test_factory(self):
        cid = self.factory.create_agent(research_request())
        evaluation = await self.factory.evaluate_agent(cid)
        self.assertEqual(self.s.capture_experience(evaluation).content.data["candidate"], cid)
        event = self.factory.get_creation_status(cid).events[-1]
        self.assertEqual(self.s.capture_experience(event).provenance.source.reference, event.event_id)

    async def test_communication(self):
        self.grant("worker", "comm:receive")
        self.grant("meta", "comm:send")
        bus = CommunicationService(self.org)
        self.i.runtime.communication = bus
        self.i.runtime.memory = MemoryService(self.org, policy=MemoryPolicy(communication_actions=("submission",)))
        mid = self.activate(self.candidate(access=Access())).memory_id
        msg = await bus.client("meta").send_to_agent("worker", {"memory_id": mid, "secret": "sensitive"})
        peer = bus.client("worker")
        await peer.receive_messages()
        peer.acknowledge(msg.message_id)
        event = bus.store.history()[-1]
        self.assertNotIn("sensitive", self.s.ingest_communication_event(event).to_json())
        result = await self.i.runtime.execute(self.probe, AgentTask("m", "remember", {"message": msg.message_id}))
        self.assertTrue(result.success, result.error)
        self.assertEqual(self.probe.saved.provenance.correlation_id, msg.header.correlation_id)
        self.assertNotIn("sensitive", self.probe.saved.to_json())
        with self.assertRaises(PermissionError):
            self.s.retrieve(mid, "meta")
        await bus.shutdown()

    async def test_optional_memory_failure_isolation(self):
        self.grant("worker", "memory:read", True)
        self.i.agents = build_infrastructure().agents
        service = MemoryService(self.org, policy=MemoryPolicy(capture_sources=()))
        engine = TaskOrchestrationEngine(self.i.runtime, self.i.registry, self.i.governance,
                                         self.org, self.i.agents, memory=MemoryIntegration(service))
        engine.submit_task(AgentTask("isolated", "alpha", required_skills={"research": .55}))
        plan = engine.plan_task("isolated")
        self.org.approve_team(plan.team_id, "admin")
        self.org.activate_team(plan.team_id)
        engine.approve_task("isolated", "admin")
        result = await engine.execute_task("isolated")
        self.assertEqual(result.state, TaskState.COMPLETED)
        actions = {e["action"] for e in engine.get_execution_history("isolated")}
        self.assertTrue({"memory_lookup_failed", "memory_capture_failed"} <= actions)

    async def test_orchestration(self):
        r = self.activate(self.candidate())
        engine = TaskOrchestrationEngine(self.i.runtime, self.i.registry, self.i.governance,
                                         self.org, self.i.agents, memory=MemoryIntegration(self.s))
        for tid, state in (("ok", TaskState.COMPLETED), ("bad", TaskState.FAILED)):
            engine.submit_task(AgentTask(tid, "alpha", {"fail": tid == "bad"}, {"research": .55}))
            plan = engine.plan_task(tid)
            self.org.approve_team(plan.team_id, "admin")
            self.org.activate_team(plan.team_id)
            engine.approve_task(tid, "admin")
            result = await engine.execute_task(tid)
            self.assertEqual(result.state, state)
            self.assertEqual(self.probe.refs[0]["memory_id"], r.memory_id)
            history = engine.get_execution_history(tid)
            saved = next(e["details"]["memory_id"] for e in history if e["action"] == "memory_captured")
            self.assertEqual(self.s.ingest_execution_result(result).memory_id, saved)
            self.assertEqual(self.s.ingest_orchestration_event(engine.repository.history(tid)[-1]).provenance.task_id, tid)
