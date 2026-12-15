from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_json(value: Any, field_name: str) -> None:
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must contain JSON-serializable values") from exc


class AgentStatus(str, Enum):
    CREATED = "created"
    INITIALIZED = "initialized"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    DISABLED = "disabled"
    TESTING = "testing"
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class AgentCapability:
    name: str
    proficiency: float = 1.0
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name or not 0 <= self.proficiency <= 1:
            raise ValueError("capability requires a name and proficiency in [0, 1]")

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "proficiency": self.proficiency, "description": self.description}


@dataclass(frozen=True)
class AgentPermission:
    name: str
    description: str = ""
    allowed_tools: tuple[str, ...] = ()
    sensitive: bool = False

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("permission name is required")

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "allowed_tools": list(self.allowed_tools), "sensitive": self.sensitive}


@dataclass
class AgentTask:
    task_id: str
    description: str
    input: dict[str, Any] = field(default_factory=dict)
    required_skills: dict[str, float] = field(default_factory=dict)
    timeout_seconds: float = 30.0
    max_cost: float | None = None

    def __post_init__(self) -> None:
        if not self.task_id or not self.description:
            raise ValueError("task id and description are required")
        if self.timeout_seconds <= 0 or (self.max_cost is not None and self.max_cost < 0):
            raise ValueError("timeout must be positive and max_cost non-negative")
        if any(not 0 <= value <= 1 for value in self.required_skills.values()):
            raise ValueError("required skill levels must be in [0, 1]")
        _validate_json(self.input, "task input")

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "description": self.description, "input": self.input,
                "required_skills": self.required_skills, "timeout_seconds": self.timeout_seconds,
                "max_cost": self.max_cost}


@dataclass
class AgentContext:
    run_id: str
    agent_id: str
    permissions: frozenset[str] = frozenset()
    config: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    cost_per_second: float = 0.0
    communication: Any = field(default=None, repr=False, compare=False)
    memory: Any = field(default=None, repr=False, compare=False)
    evaluation: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.run_id or not self.agent_id or self.cost_per_second < 0:
            raise ValueError("context requires run and agent ids and a non-negative cost rate")
        _validate_json(self.config, "context config")
        _validate_json(self.metadata, "context metadata")

    def to_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "agent_id": self.agent_id,
                "permissions": sorted(self.permissions), "config": self.config,
                "metadata": self.metadata, "cost_per_second": self.cost_per_second}


@dataclass
class AgentResult:
    task_id: str
    agent_id: str
    success: bool
    output: Any = None
    error: str | None = None
    error_type: str | None = None
    status: AgentStatus = AgentStatus.COMPLETED
    started_at: datetime | None = None
    finished_at: datetime | None = None
    resources: dict[str, float] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_json(self.output, "result output")
        _validate_json(self.resources, "result resources")
        _validate_json(self.metadata, "result metadata")

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "agent_id": self.agent_id, "success": self.success,
                "output": self.output, "error": self.error, "error_type": self.error_type,
                "status": self.status.value, "started_at": self.started_at.isoformat() if self.started_at else None,
                "finished_at": self.finished_at.isoformat() if self.finished_at else None,
                "resources": self.resources, "metadata": self.metadata}


@dataclass(frozen=True)
class AgentLifecycleEvent:
    event_id: str
    agent_id: str
    from_status: AgentStatus | None
    to_status: AgentStatus
    occurred_at: datetime
    actor: str
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_json(self.metadata, "lifecycle event metadata")

    def to_dict(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "agent_id": self.agent_id,
                "from_status": self.from_status.value if self.from_status else None,
                "to_status": self.to_status.value, "occurred_at": self.occurred_at.isoformat(),
                "actor": self.actor, "reason": self.reason, "metadata": self.metadata}


@dataclass(frozen=True)
class Mission:
    mission_id: str
    description: str
    required_skills: dict[str, float]
    budget: float = 10.0
    risk: float = 0.0
    success_criteria: tuple[str, ...] = ()


@dataclass
class AgentProfile:
    agent_id: str
    name: str
    role: str
    skills: dict[str, float]
    quality: float = 0.5
    reliability: float = 0.8
    cost: float = 1.0
    permissions: frozenset[str] = frozenset({"local_compute"})
    status: AgentStatus | str = AgentStatus.ACTIVE
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    capabilities: tuple[AgentCapability, ...] = ()
    tools: tuple[str, ...] = ()
    created_at: datetime = field(default_factory=utc_now)
    last_activity_at: datetime = field(default_factory=utc_now)
    origin: str = "manual"
    version_history: list[int] = field(default_factory=lambda: [1])
    evaluation_history: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        _validate_json(self.metadata, "agent metadata")
        _validate_json(self.evaluation_history, "agent evaluation history")

    def to_dict(self) -> dict[str, Any]:
        return {"agent_id": self.agent_id, "name": self.name, "role": self.role,
                "skills": self.skills, "quality": self.quality, "reliability": self.reliability,
                "cost": self.cost, "permissions": sorted(self.permissions), "status": self.status.value if isinstance(self.status, AgentStatus) else self.status,
                "version": self.version, "metadata": self.metadata, "description": self.description,
                "capabilities": [capability.to_dict() for capability in self.capabilities],
                "tools": list(self.tools), "created_at": self.created_at.isoformat(),
                "last_activity_at": self.last_activity_at.isoformat(), "origin": self.origin,
                "version_history": list(self.version_history), "evaluation_history": self.evaluation_history}


@dataclass
class TeamPlan:
    mission_id: str
    agent_ids: list[str]
    coverage: dict[str, float]
    estimated_cost: float
    score: float


@dataclass
class Evaluation:
    mission_id: str
    score: float
    passed: bool
    criteria_scores: dict[str, float]
    notes: list[str] = field(default_factory=list)


@dataclass
class Experience:
    mission_id: str
    task_signature: dict[str, float]
    agent_ids: list[str]
    score: float
    cost: float
    verified: bool
    outcome: str
    notes: list[str] = field(default_factory=list)
