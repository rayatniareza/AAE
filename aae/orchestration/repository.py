"""Replaceable execution-state repository; default implementation is process-local."""
from copy import deepcopy
from typing import Protocol
from .models import OrchestrationTask, ExecutionPlan, ExecutionStep, TaskExecutionEvent, TaskExecutionResult

class OrchestrationRepository(Protocol):
    def task_ids(self) -> list[str]: ...
    def save(self, task: OrchestrationTask, plan: ExecutionPlan | None = None, steps: list[ExecutionStep] | None = None) -> None: ...
    def get(self, task_id: str) -> OrchestrationTask: ...
    def plan(self, task_id: str) -> ExecutionPlan | None: ...
    def steps_for(self, task_id: str) -> list[ExecutionStep]: ...
    def append_event(self, event: TaskExecutionEvent) -> None: ...
    def history(self, task_id: str) -> list[TaskExecutionEvent]: ...
    def save_result(self, task_id: str, result: TaskExecutionResult) -> None: ...
    def result(self, task_id: str) -> TaskExecutionResult | None: ...

class InMemoryOrchestrationRepository:
    def task_ids(self) -> list[str]:
        return list(self.tasks)

    def __init__(self):
        self.tasks = {}; self.plans = {}; self.steps = {}; self.events = {}; self.results = {}
    def save(self, task, plan=None, steps=None):
        self.tasks[task.task.task_id] = deepcopy(task)
        if plan is not None: self.plans[task.task.task_id] = deepcopy(plan)
        if steps is not None: self.steps[task.task.task_id] = deepcopy(steps)
    def get(self, task_id): return deepcopy(self.tasks[task_id])
    def plan(self, task_id): return deepcopy(self.plans.get(task_id))
    def steps_for(self, task_id): return deepcopy(self.steps.get(task_id, []))
    def append_event(self, event): self.events.setdefault(event.task_id, []).append(deepcopy(event))
    def history(self, task_id): return deepcopy(self.events.get(task_id, []))
    def save_result(self, task_id, result): self.results[task_id] = deepcopy(result)
    def result(self, task_id): return deepcopy(self.results.get(task_id))
