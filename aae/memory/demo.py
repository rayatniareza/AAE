"""Replay a measured local task outcome through governed knowledge review."""
from aae.agents.infrastructure import build_infrastructure
from aae.models import AgentTask
from aae.orchestration import TaskOrchestrationEngine, TaskState
from aae.organization.self_organization import SelfOrganizationEngine
from . import MemoryAccessPolicy, MemoryIntegration, MemoryService


async def run_demo() -> dict:
    infra = build_infrastructure()
    org = SelfOrganizationEngine(infra.registry, infra.governance)
    service = MemoryService(org)
    infra.runtime.memory = service
    infra.registry.change_permission("worker", "memory:read", actor="admin",
                                     governance=infra.governance, approved=True)
    engine = TaskOrchestrationEngine(infra.runtime, infra.registry, infra.governance, org,
                                     infra.agents, memory=MemoryIntegration(service))

    async def execute(task):
        engine.submit_task(task)
        plan = engine.plan_task(task.task_id)
        org.approve_team(plan.team_id, "admin")
        org.activate_team(plan.team_id)
        engine.approve_task(task.task_id, "admin")
        result = await engine.execute_task(task.task_id)
        if result.state != TaskState.COMPLETED:
            raise RuntimeError(result.errors)
        return engine.get_execution_history(task.task_id)

    history = await execute(AgentTask("trial", "Run a local trial", {"sample": 1}, {"research": .55}))
    source = next(e["details"]["memory_id"] for e in history if e["action"] == "memory_captured")
    raw = service.get_history(source, "admin")[0][0]
    service.validate_memory(source, "governance", ["task:trial/result"])
    candidate = service.extract(source, "outcome", "admin", MemoryAccessPolicy("ecosystem"))
    mid = candidate.memory_id
    review = service.validate_memory(mid, "governance", ["task:trial/history"])
    try:
        service.approve_memory(mid, "worker")
    except PermissionError as exc:
        denial = str(exc)
    else:
        raise AssertionError("unauthorized approval succeeded")
    approved = service.approve_memory(mid, "admin")
    active = service.activate_memory(mid, "admin")
    followup = AgentTask("followup", "Review the trial outcome", required_skills={"research": .55})
    hits = service.retrieve_for_task(followup, "worker")
    history = await execute(followup)
    refs = next(e["details"]["references"] for e in history if e["action"] == "memory_references")
    return {"raw": raw.to_dict(), "candidate": candidate.to_dict(), "validation": review.to_dict(),
            "approved": approved.state, "active": active.to_dict(), "denial": denial,
            "relevance": hits[0].explanation, "followup_references": refs,
            "audit": [e.to_dict() for e in service.get_history(mid, "admin")[1]]}
