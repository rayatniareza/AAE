"""Configurable formation, evaluation, reorganization, and factory policies."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SelfOrganizationPolicy:
    max_team_size: int = 5
    max_candidates: int = 30
    max_cost: float = 10.0
    minimum_team_score: float = .45
    minimum_coverage: float = .60
    minimum_reorganization_improvement: float = .05
    cost_penalty: float = .04
    evaluation_weights: dict[str, float] = field(default_factory=lambda: {
        "capability_coverage": .24,
        "skill_proficiency": .20,
        "role_suitability": .12,
        "composition": .10,
        "permission_compatibility": .14,
        "cost_efficiency": .10,
        "execution_efficiency": .06,
        "redundancy": .04,
    })
    recommend_agent_creation: bool = True
    auto_submit_factory_requests: bool = False
    factory_gap_threshold: float = .35

    def __post_init__(self) -> None:
        if self.max_team_size < 1 or self.max_candidates < 1 or self.max_cost <= 0:
            raise ValueError("team and candidate limits must be positive")
        if not 0 <= self.minimum_team_score <= 1 or not 0 <= self.minimum_coverage <= 1:
            raise ValueError("team score and coverage thresholds must be in [0, 1]")
        if self.minimum_reorganization_improvement < 0 or self.cost_penalty < 0:
            raise ValueError("reorganization threshold and cost penalty must be non-negative")
        if any(value < 0 for value in self.evaluation_weights.values()) or sum(self.evaluation_weights.values()) <= 0:
            raise ValueError("evaluation weights must be non-negative with positive total")
