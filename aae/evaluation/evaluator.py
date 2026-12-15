from __future__ import annotations

from aae.models import Evaluation, Mission, TeamPlan


class Evaluator:
    """Scores observable capability coverage, independently of the planning code."""
    def evaluate(self, mission: Mission, plan: TeamPlan, reliability_by_id: dict[str, float]) -> Evaluation:
        scores = {skill: plan.coverage.get(skill, 0.0) for skill in mission.required_skills}
        coverage = sum(mission.required_skills[k] * v for k, v in scores.items()) / max(sum(mission.required_skills.values()), 1e-9)
        reliability = sum(reliability_by_id.get(a, 0.0) for a in plan.agent_ids) / max(len(plan.agent_ids), 1)
        total = max(0.0, min(1.0, 0.8 * coverage + 0.2 * reliability))
        return Evaluation(mission.mission_id, total, total >= 0.65, scores, ["Deterministic capability rubric; no model judge used."])
