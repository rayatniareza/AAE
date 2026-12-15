from __future__ import annotations

import argparse
import asyncio
import json

from aae.agents.infrastructure import build_infrastructure
from aae.agents.factory import AgentFactory
from aae.agents.factory.models import AgentCreationRequest
from aae.experiments.runner import run_experiment, save_result, seed_registry
from aae.models import AgentTask, Mission
from aae.organization.selector import form_team
from aae.organization.self_organization import SelfOrganizationEngine
from aae.orchestration import TaskOrchestrationEngine, TaskExecutionPolicy


def main() -> None:
    parser = argparse.ArgumentParser(prog="aae", description="Autonomous Agent Ecosystem prototype")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="form and display a team for a sample mission")
    sub.add_parser("infra-demo", help="run the end-to-end agent runtime demonstration")
    sub.add_parser("factory-demo", help="create, test, approve, and activate a mock Research Agent")
    sub.add_parser("organization-demo", help="form and reorganize a governed agent team")
    sub.add_parser("orchestration-demo", help="plan and execute a governed multi-step task")
    sub.add_parser("communication-demo", help="exchange governed local agent messages")
    sub.add_parser("memory-demo", help="capture, review and reuse governed memory")
    exp = sub.add_parser("experiment", help="run the static-versus-dynamic benchmark")
    exp.add_argument("--episodes", type=int, default=30)
    exp.add_argument("--seed", type=int, default=7)
    exp.add_argument("--output", default="results.json")
    args = parser.parse_args()
    if args.command == "demo":
        registry = seed_registry()
        mission = Mission("demo-1", "Research and implement a small validated prototype", {"research": .3, "coding": .3, "testing": .25, "analysis": .15}, budget=4.2)
        plan = form_team(registry.list_active(), mission)
        print(json.dumps({"mission": mission.description, "team": plan.agent_ids, "coverage": plan.coverage, "estimated_cost": plan.estimated_cost, "objective_score": plan.score}, indent=2))
    elif args.command == "memory-demo":
        from aae.memory.demo import run_demo
        print(json.dumps(asyncio.run(run_demo()), indent=2))
    elif args.command == "communication-demo":
        from aae.communication.demo import run_demo
        print(json.dumps(asyncio.run(run_demo()), indent=2))
    elif args.command == "factory-demo":
        async def run_factory_demo() -> None:
            infra = build_infrastructure()
            factory = AgentFactory(infra.registry, infra.governance, infra.runtime)
            request = AgentCreationRequest(
                name="Research Specialist", role="research", description="Deterministic research support candidate.",
                required_skills={"research": .9}, required_capabilities=("research", "source_synthesis"),
                permitted_tools=("search",), requested_permissions=("tool:search",),
                runtime_config={"output_label": "research-demo"}, creation_reason="Demonstrate governed creation.",
                originating_agent_id="builder", template_id="research")
            candidate_id = factory.create_agent(request)
            evaluation = await factory.evaluate_agent(candidate_id)
            if not evaluation.eligible_for_approval:
                raise RuntimeError(f"factory candidate failed evaluation: {evaluation.errors}")
            factory.approve_agent(candidate_id, "admin")
            profile = factory.activate_agent(candidate_id)
            mission = Mission("factory-discovery", "discover research agent", {"research": .8})
            plan = form_team(infra.registry, mission)
            task = AgentTask("production-research-1", "Run a post-activation research task", {"topic": "AAE infrastructure"})
            result = await infra.runtime.execute(factory.get_runtime_agent(candidate_id), task)
            print(json.dumps({"candidate_id": candidate_id, "final_state": factory.get_creation_status(candidate_id).state.value,
                              "registry_status": profile.status.value, "evaluation": evaluation.to_dict(),
                              "discovered_by_selector": candidate_id in plan.agent_ids,
                              "production_result": result.to_dict(),
                              "factory_lifecycle": [event.to_dict() for event in factory.get_creation_status(candidate_id).events]}, indent=2))
        asyncio.run(run_factory_demo())
    elif args.command == "organization-demo":
        infra = build_infrastructure()
        engine = SelfOrganizationEngine(infra.registry, infra.governance)
        task = AgentTask("org-demo-1", "Research and implement a validated local prototype",
                         {"required_capabilities": {"research": .45}, "complexity": "medium",
                          "expected_deliverables": ["research notes", "prototype verification"]},
                         {"research": .45, "coding": .55})
        formed = engine.form_team(task)
        if not formed.suitable:
            raise RuntimeError(f"no suitable initial team: {formed.evaluation.missing_requirements}")
        engine.approve_team(formed.team.team_id, "admin")
        active = engine.activate_team(formed.team.team_id)
        revised_task = AgentTask("org-demo-2", "Research, implement, and test a local prototype",
                         {"required_capabilities": {"research": .45, "testing": .8},
                          "complexity": "high", "expected_deliverables": ["research notes", "prototype verification", "test report"]},
                         {"research": .45, "coding": .55, "testing": .8})
        proposal = engine.reorganize_team(active.team_id, revised_task, "testing responsibility added")
        if proposal.recommended:
            engine.approve_reorganization(proposal.proposal_id, "admin")
            updated = engine.apply_reorganization(proposal.proposal_id)
        else:
            updated = engine.get_team(active.team_id)
        print(json.dumps({"initial_team": formed.to_dict(),
                          "reorganization_proposal": proposal.to_dict(),
                          "updated_team": updated.to_dict(),
                          "team_history": [event.to_dict() for event in engine.get_team_history(active.team_id)]}, indent=2))
    elif args.command == "orchestration-demo":
        async def run_orchestration_demo() -> None:
            infra = build_infrastructure()
            organization = SelfOrganizationEngine(infra.registry, infra.governance)
            orchestrator = TaskOrchestrationEngine(infra.runtime, infra.registry, infra.governance,
                organization, infra.agents)
            task = AgentTask("orchestration-demo-1", "Research, analyze, and prepare a verified summary", {
                "steps": [
                    {"id": "research", "description": "Collect deterministic research notes", "required_skills": {"research": .45}},
                    {"id": "analysis", "description": "Analyze the research notes", "required_skills": {"analysis": .45}},
                    {"id": "summary", "description": "Prepare a final verified summary", "depends_on": ["research", "analysis"], "required_skills": {"coding": .4}},
                ]}, timeout_seconds=5)
            orchestrator.submit_task(task, {"requested_by": "demo-client", "policy": TaskExecutionPolicy(max_concurrency=2)})
            plan = orchestrator.plan_task(task.task_id)
            team_id = orchestrator.get_task_status(task.task_id).team_id
            organization.approve_team(team_id, "admin")
            team = organization.activate_team(team_id)
            orchestrator.approve_task(task.task_id, "admin")
            result = await orchestrator.execute_task(task.task_id)
            print(json.dumps({"task_id": task.task_id, "team_id": team.team_id,
                "team_members": team.agent_ids, "execution_plan": plan.to_dict(),
                "result": result.to_dict(), "history": orchestrator.get_execution_history(task.task_id)}, indent=2))
        asyncio.run(run_orchestration_demo())
    elif args.command == "infra-demo":
        async def run_demo() -> None:
            infra = build_infrastructure()
            mission = Mission("infra-mission-1", "Research agent runtime lifecycle", {"research": .7, "analysis": .3})
            selected = form_team(infra.registry, mission)
            worker = infra.agents["worker"]
            task = AgentTask("research-task-1", "Summarize the sample research mission", {"mission": mission.description}, mission.required_skills)
            result = await infra.runtime.execute(worker, task)
            evaluator = infra.agents["evaluator"]
            evaluation_task = AgentTask("evaluation-task-1", "Independently verify the worker result", {"result": result.to_dict()})
            evaluation = await infra.runtime.execute(evaluator, evaluation_task)
            print(json.dumps({"registered_agents": [a.agent_id for a in infra.registry.all()],
                              "selected_agents": selected.agent_ids, "worker_result": result.to_dict(),
                              "evaluator_result": evaluation.to_dict(),
                              "worker_lifecycle": [event.to_dict() for event in infra.runtime.lifecycle.history("worker")],
                              "evaluator_lifecycle": [event.to_dict() for event in infra.runtime.lifecycle.history("evaluator")]}, indent=2))
        asyncio.run(run_demo())
    else:
        result = run_experiment(args.episodes, args.seed)
        path = save_result(result, args.output)
        print(json.dumps({"groups": result["groups"], "saved_to": str(path.resolve())}, indent=2))
