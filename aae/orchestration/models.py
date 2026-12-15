"""Serializable contracts for dependency-aware task execution."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import json
from typing import Any
from uuid import uuid4

from aae.models import AgentResult, AgentTask, utc_now


class TaskState(str, Enum):
    SUBMITTED = "SUBMITTED"; ANALYZING = "ANALYZING"; PLANNED = "PLANNED"
    PENDING_APPROVAL = "PENDING_APPROVAL"; APPROVED = "APPROVED"; SCHEDULED = "SCHEDULED"
    RUNNING = "RUNNING"; PAUSED = "PAUSED"; AGGREGATING = "AGGREGATING"
    COMPLETED = "COMPLETED"; PARTIAL = "PARTIAL"; FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"; CANCELLED = "CANCELLED"; REJECTED = "REJECTED"


class StepState(str, Enum):
    PENDING = "PENDING"; READY = "READY"; RUNNING = "RUNNING"; RETRYING = "RETRYING"
    SUCCEEDED = "SUCCEEDED"; FAILED = "FAILED"; TIMED_OUT = "TIMED_OUT"
    SKIPPED = "SKIPPED"; CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class TaskExecutionPolicy:
    max_retries: int = 0
    retry_delay_seconds: float = 0.0
    step_timeout_seconds: float = 30.0
    max_concurrency: int = 4
    max_concurrency_per_agent: int = 1
    allow_partial_results: bool = True
    def __post_init__(self):
        if self.max_retries < 0 or self.retry_delay_seconds < 0 or self.step_timeout_seconds <= 0 or self.max_concurrency < 1 or self.max_concurrency_per_agent < 1:
            raise ValueError("invalid execution policy limits")


@dataclass
class OrchestrationTask:
    task: AgentTask
    expected_output: dict[str, Any] = field(default_factory=dict)
    priority: int = 0
    requested_by: str = "user"
    team_id: str | None = None
    deadline: datetime | None = None
    policy: TaskExecutionPolicy = field(default_factory=TaskExecutionPolicy)
    constraints: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    state: TaskState = TaskState.SUBMITTED
    created_at: datetime = field(default_factory=utc_now)
    def __post_init__(self):
        if not self.task.task_id or not self.requested_by: raise ValueError("task id and requester are required")
        if self.deadline is not None and self.deadline.tzinfo is None: raise ValueError("deadline must be timezone-aware")
        for value, name in ((self.expected_output,"expected output"),(self.constraints,"constraints"),(self.provenance,"provenance")):
            try: json.dumps(value)
            except (TypeError,ValueError) as exc: raise ValueError(f"{name} must be JSON serializable") from exc
    def to_dict(self):
        return {"task":self.task.to_dict(),"expected_output":self.expected_output,"priority":self.priority,
            "requested_by":self.requested_by,"team_id":self.team_id,"deadline":self.deadline.isoformat() if self.deadline else None,
            "policy":{name:getattr(self.policy,name) for name in self.policy.__dataclass_fields__},
            "constraints":self.constraints,"provenance":self.provenance,"state":self.state.value,"created_at":self.created_at.isoformat()}


@dataclass
class TaskDependency:
    predecessor_id: str
    successor_id: str
    def __post_init__(self):
        if not self.predecessor_id or not self.successor_id: raise ValueError("dependency references must be non-empty")
    def to_dict(self): return {"predecessor_id":self.predecessor_id,"successor_id":self.successor_id}


@dataclass
class TaskNode:
    node_id: str
    description: str
    input: dict[str, Any] = field(default_factory=dict)
    required_skills: dict[str, float] = field(default_factory=dict)
    required_capabilities: dict[str, float] = field(default_factory=dict)
    required_permissions: tuple[str, ...] = ()
    expected_output: dict[str, Any] = field(default_factory=dict)
    dependencies: tuple[str, ...] = ()
    preferred_agent_id: str | None = None
    def __post_init__(self):
        if not self.node_id or not self.description: raise ValueError("task node id and description are required")
        if any(not key or not 0 <= level <= 1 for key,level in (*self.required_skills.items(),*self.required_capabilities.items())):
            raise ValueError("required skill and capability levels must be in [0, 1]")
        try: json.dumps((self.input,self.expected_output))
        except (TypeError,ValueError) as exc: raise ValueError("task node data must be JSON serializable") from exc
    def to_dict(self):
        return {"node_id":self.node_id,"description":self.description,"input":self.input,
            "required_skills":self.required_skills,"required_capabilities":self.required_capabilities,
            "required_permissions":list(self.required_permissions),"expected_output":self.expected_output,
            "dependencies":list(self.dependencies),"preferred_agent_id":self.preferred_agent_id}


@dataclass
class TaskAssignment:
    node_id: str
    agent_id: str
    rationale: str
    score: float
    def to_dict(self): return {"node_id":self.node_id,"agent_id":self.agent_id,"rationale":self.rationale,"score":self.score}


@dataclass
class ExecutionStep:
    node: TaskNode
    assignment: TaskAssignment | None = None
    state: StepState = StepState.PENDING
    attempts: int = 0
    results: list[AgentResult] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    def to_dict(self):
        return {"node":self.node.to_dict(),"assignment":self.assignment.to_dict() if self.assignment else None,
            "state":self.state.value,"attempts":self.attempts,"results":[r.to_dict() for r in self.results],
            "started_at":self.started_at.isoformat() if self.started_at else None,
            "finished_at":self.finished_at.isoformat() if self.finished_at else None}


@dataclass
class ExecutionPlan:
    task_id: str
    nodes: list[TaskNode]
    dependencies: list[TaskDependency]
    parallel_groups: list[list[str]]
    team_id: str | None = None
    assignments: list[TaskAssignment] = field(default_factory=list)
    created_at: datetime = field(default_factory=utc_now)
    def to_dict(self):
        return {"task_id": self.task_id, "nodes": [{"node_id": n.node_id, "description": n.description, "input": n.input,
                "required_skills": n.required_skills, "required_capabilities": n.required_capabilities,
                "required_permissions": list(n.required_permissions), "expected_output": n.expected_output,
                "dependencies": list(n.dependencies), "preferred_agent_id": n.preferred_agent_id} for n in self.nodes],
                "dependencies": [{"predecessor_id": d.predecessor_id, "successor_id": d.successor_id} for d in self.dependencies],
                "parallel_groups": self.parallel_groups, "team_id": self.team_id,
                "assignments": [a.__dict__ for a in self.assignments], "created_at": self.created_at.isoformat()}


@dataclass
class AgentExecution:
    node_id: str
    agent_id: str
    attempt: int
    result: AgentResult
    def to_dict(self): return {"node_id":self.node_id,"agent_id":self.agent_id,"attempt":self.attempt,"result":self.result.to_dict()}


@dataclass
class TaskExecutionEvent:
    task_id: str
    action: str
    actor_id: str
    occurred_at: datetime = field(default_factory=utc_now)
    details: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: str(uuid4()))
    def to_dict(self): return {"event_id": self.event_id, "task_id": self.task_id, "action": self.action,
        "actor_id": self.actor_id, "occurred_at": self.occurred_at.isoformat(), "details": self.details}


@dataclass
class TaskExecutionResult:
    task_id: str
    state: TaskState
    outputs: dict[str, Any]
    step_results: dict[str, list[dict[str, Any]]]
    errors: list[str] = field(default_factory=list)
    missing_outputs: list[str] = field(default_factory=list)
    total_cost: float = 0.0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    def to_dict(self): return {"task_id": self.task_id, "state": self.state.value, "outputs": self.outputs,
        "step_results": self.step_results, "errors": self.errors, "missing_outputs": self.missing_outputs,
        "total_cost": self.total_cost, "started_at": self.started_at.isoformat() if self.started_at else None,
        "finished_at": self.finished_at.isoformat() if self.finished_at else None}
