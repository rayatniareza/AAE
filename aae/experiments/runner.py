from __future__ import annotations

import json
import random
from dataclasses import asdict
from pathlib import Path
from statistics import mean

from aae.agents.factory import AgentFactory
from aae.agents.registry import AgentRegistry
from aae.evaluation.evaluator import Evaluator
from aae.models import AgentProfile, Experience, Mission, TeamPlan
from aae.organization.selector import form_team
from aae.memory.store import CollectiveMemory

SKILLS = ("research", "coding", "testing", "analysis")


def seed_registry() -> AgentRegistry:
    registry = AgentRegistry()
    profiles = [
        ("manager", "Manager", {"analysis": .65, "research": .35, "testing": .25}, .85, 1.0),
        ("research", "Researcher", {"research": .95, "analysis": .70, "testing": .20}, .90, 1.3),
        ("developer", "Developer", {"coding": .95, "analysis": .40, "testing": .45}, .87, 1.4),
        ("critic", "Critic", {"testing": .90, "analysis": .80, "research": .30}, .90, 1.1),
        ("analyst", "Analyst", {"analysis": .95, "research": .55, "coding": .20}, .88, 1.2),
        ("generalist", "Generalist", {"research": .50, "coding": .50, "testing": .50, "analysis": .50}, .75, .8),
    ]
    for aid, name, skills, quality, cost in profiles:
        registry.register(AgentProfile(aid, name, name.lower(), skills, quality, .85, cost))
    return registry


def make_missions(episodes: int, rng: random.Random) -> list[Mission]:
    tasks = [
        ("research", {"research": .55, "analysis": .30, "testing": .15}),
        ("implementation", {"coding": .55, "testing": .30, "analysis": .15}),
        ("audit", {"testing": .45, "analysis": .35, "research": .20}),
        ("mixed", {"research": .25, "coding": .25, "testing": .25, "analysis": .25}),
    ]
    missions = []
    for i in range(episodes):
        name, skills = tasks[i % len(tasks)]
        # Small seeded drift rewards adaptation without changing task definitions unpredictably.
        varied = {k: max(.05, v + rng.uniform(-.04, .04)) for k, v in skills.items()}
        missions.append(Mission(f"episode_{i+1:04d}", name, varied, budget=4.2, success_criteria=tuple(varied)))
    return missions


def run_experiment(episodes: int = 30, seed: int = 7) -> dict:
    if episodes < 1:
        raise ValueError("episodes must be at least 1")
    rng = random.Random(seed)
    registry = seed_registry()
    evaluator = Evaluator()
    memory = CollectiveMemory()
    fixed_ids = ["manager", "research", "developer", "critic"]
    dynamic_rows, static_rows = [], []
    factory = AgentFactory()

    for mission in make_missions(episodes, rng):
        active = registry.list_active()
        dynamic = form_team(active, mission, max_agents=4)
        gaps = [s for s, required in mission.required_skills.items() if dynamic.coverage.get(s, 0) < required * .6]
        # Exercise the guarded factory; only activate a specialist if the proposal is valid.
        if gaps:
            skill = max(gaps, key=lambda s: mission.required_skills[s])
            proposal = factory.propose(skill, .45, .2, .5, .05, len(registry.all()))
            if proposal.candidate:
                registry.register(proposal.candidate)
                registry.activate(proposal.candidate.agent_id, actor="experiment.validation", validation_approved=True)
                dynamic = form_team(registry.list_active(), mission, max_agents=4)
        dynamic_eval = evaluator.evaluate(mission, dynamic, {a.agent_id: a.reliability for a in registry.all()})
        dynamic_rows.append({"score": dynamic_eval.score, "passed": dynamic_eval.passed, "cost": dynamic.estimated_cost, "agents": len(dynamic.agent_ids)})
        memory.add(Experience(mission.mission_id, mission.required_skills, dynamic.agent_ids, dynamic_eval.score, dynamic.estimated_cost, True, "success" if dynamic_eval.passed else "failure"))

        fixed_agents = [registry.get(aid) for aid in fixed_ids]
        # Fixed roster baseline: all four members stay assigned in every episode.
        static_coverage = {skill: min(1.0, sum(a.skills.get(skill, 0.0) for a in fixed_agents) / max(required, 1e-9)) for skill, required in mission.required_skills.items()}
        static_score = sum(mission.required_skills[s] * v for s, v in static_coverage.items()) / max(sum(mission.required_skills.values()), 1e-9)
        static_plan = TeamPlan(mission.mission_id, fixed_ids.copy(), static_coverage, sum(a.cost for a in fixed_agents), static_score)
        static_eval = evaluator.evaluate(mission, static_plan, {a.agent_id: a.reliability for a in fixed_agents})
        static_rows.append({"score": static_eval.score, "passed": static_eval.passed, "cost": static_plan.estimated_cost, "agents": len(fixed_ids)})

    def summarize(rows: list[dict]) -> dict:
        return {"success_rate": mean(float(r["passed"]) for r in rows), "mean_score": mean(r["score"] for r in rows), "mean_cost": mean(r["cost"] for r in rows), "mean_agents": mean(r["agents"] for r in rows)}

    return {"experiment": "static_vs_dynamic_team", "seed": seed, "episodes": episodes, "note": "Synthetic deterministic benchmark; results are illustrative and do not establish external validity.", "groups": {"static": summarize(static_rows), "dynamic": summarize(dynamic_rows)}, "episodes_data": {"static": static_rows, "dynamic": dynamic_rows}, "memory_entries": len(memory.all()), "final_agent_count": len(registry.all())}


def save_result(result: dict, output: str | Path) -> Path:
    path = Path(output)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return path
