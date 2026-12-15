"""Deterministic planner for explicit structured subtasks."""
from .exceptions import PlanningError
from .models import ExecutionPlan, TaskDependency, TaskNode

class TaskPlanner:
    def plan(self, task, team_id=None):
        raw = task.task.input.get("steps")
        if raw is None:
            nodes = [TaskNode(task.task.task_id, task.task.description, dict(task.task.input),
                              dict(task.task.required_skills), expected_output=dict(task.expected_output))]
        else:
            if not isinstance(raw, list) or not raw: raise PlanningError("steps must be a non-empty list")
            nodes = []
            for i, item in enumerate(raw):
                if not isinstance(item, dict): raise PlanningError("each step must be an object")
                nid = str(item.get("id", f"step-{i+1}"))
                if any(n.node_id == nid for n in nodes): raise PlanningError(f"duplicate step id: {nid}")
                deps = item.get("depends_on", item.get("dependencies", []))
                if isinstance(deps, str): deps = [deps]
                nodes.append(TaskNode(nid, str(item.get("description", nid)), dict(item.get("input", {})),
                    dict(item.get("required_skills", {})), dict(item.get("required_capabilities", {})),
                    tuple(item.get("required_permissions", ())), dict(item.get("expected_output", {})), tuple(deps), item.get("agent_id")))
        ids = {n.node_id for n in nodes}
        for node in nodes:
            unknown = set(node.dependencies) - ids
            if unknown: raise PlanningError(f"unresolved dependencies for {node.node_id}: {sorted(unknown)}")
            if node.node_id in node.dependencies: raise PlanningError("a step cannot depend on itself")
        groups, remaining, completed = [], {n.node_id: set(n.dependencies) for n in nodes}, set()
        while remaining:
            ready = sorted(k for k, deps in remaining.items() if deps <= completed)
            if not ready: raise PlanningError("task dependency graph contains a cycle")
            groups.append(ready); completed.update(ready)
            for k in ready: remaining.pop(k)
        dependencies = [TaskDependency(dep, node.node_id) for node in nodes for dep in node.dependencies]
        return ExecutionPlan(task.task.task_id, nodes, dependencies, groups, team_id)
