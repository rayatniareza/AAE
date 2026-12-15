"""Snapshot contracts. Wire serializes enums, UTC timestamps and nested dataclasses."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import isfinite
from uuid import uuid4

from aae.communication.models import Wire, validate_json
from aae.models import utc_now


def uid() -> str:
    return str(uuid4())


class EvaluationError(ValueError):
    """Invalid evidence, policy or lifecycle transition."""


class EvaluationScope(StrEnum):
    AGENT = "agent"
    TEAM = "team"
    TASK = "task"
    MEMORY = "memory"
    ECOSYSTEM = "ecosystem"


class EvaluationStatus(StrEnum):
    COMPLETE = "complete"
    INSUFFICIENT = "insufficient_evidence"


@dataclass(frozen=True)
class EvaluationTarget(Wire):
    scope: EvaluationScope
    target_id: str
    version: int | None = None
    population: str = ""


@dataclass(frozen=True)
class EvaluationPolicy(Wire):
    version: str = "1"
    weights: dict[str, float] = field(default_factory=dict)
    min_samples: int = 1
    start: datetime | None = None
    end: datetime | None = None
    required: tuple[str, ...] = ()
    failure_threshold: int = 2
    cost_limit: float | None = None

    def __post_init__(self):
        if not self.version or any(type(n) is not int or n < 1 for n in (self.min_samples, self.failure_threshold)):
            raise EvaluationError("invalid evaluation policy")
        if any(not isfinite(v) or v < 0 for v in self.weights.values()):
            raise EvaluationError("invalid metric weight")
        if self.cost_limit is not None and not 0 < self.cost_limit < float("inf"):
            raise EvaluationError("invalid cost limit")
        if any(d.utcoffset() is None for d in (self.start, self.end) if d):
            raise EvaluationError("timezone required")
        if self.start and self.end and self.start >= self.end:
            raise EvaluationError("invalid period")

    def includes(self, stamp: datetime) -> bool:
        return (not self.start or stamp >= self.start) and (not self.end or stamp < self.end)


@dataclass(frozen=True)
class MetricDefinition(Wire):
    metric_id: str
    name: str
    description: str
    scopes: tuple[str, ...]
    input_key: str
    method: str = "mean"
    unit: str = "ratio"
    direction: str = "higher"
    normalization: str = "unit"
    weight: float = 1
    minimum: int = 1
    availability: str = "observations"
    origin: str = "derived"

    def __post_init__(self):
        if not all((self.metric_id, self.name, self.description, self.scopes, self.input_key, self.unit)):
            raise EvaluationError("incomplete metric")
        if (self.method not in ("mean", "sum", "count", "consistency")
                or self.direction not in ("higher", "lower", "neutral")
                or self.normalization not in ("unit", "none", "inverse")
                or self.origin not in ("measured", "derived", "estimated")
                or self.availability != "observations" or type(self.minimum) is not int
                or self.minimum < 1 or not isfinite(self.weight) or self.weight < 0
                or not set(self.scopes) <= set(EvaluationScope)):
            raise EvaluationError("invalid metric definition")


EvaluationMetric = MetricDefinition


@dataclass(frozen=True)
class EvaluationEvidence(Wire):
    source: str
    reference: str
    timestamp: datetime
    values: dict


@dataclass(frozen=True)
class MetricResult(Wire):
    raw: float | None
    score: float | None
    samples: int
    origin: str
    references: tuple[str, ...]
    unit: str


@dataclass(frozen=True)
class EvaluationComparison(Wire):
    previous_id: str
    current_id: str
    delta: float | None
    differences: dict
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class EvaluationBaseline(Wire):
    target: EvaluationTarget
    evaluation_id: str
    created_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class Evaluation(Wire):
    target: EvaluationTarget
    evaluator_id: str
    policy: EvaluationPolicy
    evidence: tuple[EvaluationEvidence, ...]
    metrics: dict[str, MetricResult]
    overall_score: float | None
    confidence: float
    status: EvaluationStatus
    warnings: tuple[str, ...]
    baseline_id: str | None
    evaluation_id: str = field(default_factory=uid)
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class EvaluationReport(Wire):
    evaluation: Evaluation
    classification: str
    strengths: tuple[str, ...]
    weaknesses: tuple[str, ...]
    gaps: tuple[str, ...]
    recommendations: tuple[str, ...]
    comparison: EvaluationComparison | None


@dataclass(frozen=True)
class EvaluationHistory(Wire):
    evaluations: tuple[Evaluation, ...]


@dataclass(frozen=True)
class ImprovementOpportunity(Wire):
    target: EvaluationTarget
    category: str
    description: str
    evaluation_ids: tuple[str, ...]
    references: tuple[str, ...]
    priority: int
    confidence: float
    suggested_actions: tuple[str, ...]
    constraints: str = "Review comparable observations before deployment"
    estimated_impact: float | None = None
    opportunity_id: str = field(default_factory=uid)


@dataclass(frozen=True)
class EvolutionAction(Wire):
    kind: str
    value: object

    def __post_init__(self):
        validate_json(self.value)


@dataclass(frozen=True)
class EvolutionApproval(Wire):
    actor: str
    decision: str
    reason: str = ""
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class EvolutionExecution(Wire):
    before: dict
    after: dict
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class EvolutionOutcome(Wire):
    proposal_id: str
    comparison: EvaluationComparison
    classification: str
    expected: str
    regressions: tuple[str, ...]
    timestamp: datetime = field(default_factory=utc_now)


@dataclass
class EvolutionProposal(Wire):
    opportunity: ImprovementOpportunity
    action: EvolutionAction
    proposer: str
    expected_benefit: str
    risk: str
    approvals_required: int
    recovery: str
    required_permissions: tuple[str, ...] = ("governance approval",)
    estimated_cost: float | None = None
    proposal_id: str = field(default_factory=uid)
    created_at: datetime = field(default_factory=utc_now)
    status: str = "DRAFT"
    snapshot: dict = field(default_factory=dict)
    approvals: list[EvolutionApproval] = field(default_factory=list)
    execution: EvolutionExecution | None = None
    outcome: EvolutionOutcome | None = None
    rollback: EvolutionExecution | None = None
    failure: str | None = None
