"""Trusted host adapters. Store summaries and stable references, never inbox bodies."""
from aae.agents.factory.models import AgentEvaluation, FactoryLifecycleEvent
from aae.communication.models import CommunicationEvent
from aae.models import AgentResult
from aae.orchestration.models import TaskExecutionEvent, TaskExecutionResult
from aae.organization.self_organization.models import TeamLifecycleEvent
from .models import MemoryContent, MemoryPolicy, MemoryProvenance, MemorySource


def normalize(event, policy: MemoryPolicy) -> tuple[MemoryContent, MemoryProvenance]:
    task = execution = correlation = None
    stamp = getattr(event, "occurred_at", None) or getattr(event, "finished_at", None)
    if isinstance(event, AgentResult):
        task = execution = event.task_id
        source = MemorySource("runtime", task, event.agent_id)
        data = {"success": event.success, "error_type": event.error_type, "resources": event.resources}
    elif isinstance(event, TaskExecutionResult):
        task = event.task_id
        source = MemorySource("orchestration", task, "orchestrator")
        data = {"outcome": event.state.value, "steps": sorted(event.step_results),
                "attempts": {k: len(v) for k, v in event.step_results.items()},
                "failures": len(event.errors), "cost": event.total_cost}
    elif isinstance(event, TaskExecutionEvent):
        task = event.task_id
        execution = event.details.get("execution_id")
        source = MemorySource("task_event", event.event_id, "orchestrator")
        data = {"action": event.action, "actor": event.actor_id, "state": event.details.get("to")}
    elif isinstance(event, TeamLifecycleEvent):
        source = MemorySource("team", event.event_id, "organization")
        data = {"team": event.team_id, "state": event.to_status.value, "reason": event.reason,
                "actor": event.actor_id, "proposal": event.details.get("proposal_id")}
    elif isinstance(event, FactoryLifecycleEvent):
        source = MemorySource("factory", event.event_id, "factory")
        data = {"candidate": event.candidate_id, "state": event.to_state.value, "actor": event.actor_id}
    elif isinstance(event, AgentEvaluation):
        source = MemorySource("evaluation", event.candidate_id, "factory")
        data = {"candidate": event.candidate_id, "score": event.score, "eligible": event.eligible_for_approval}
    elif isinstance(event, CommunicationEvent):
        if event.action not in policy.communication_actions:
            raise ValueError("communication event outside capture policy")
        source = MemorySource("communication", event.event_id, event.actor)
        correlation = event.details.get("correlation_id") or event.message_id
        task = event.details.get("task_id")
        execution = event.details.get("execution_id")
        data = {"message_id": event.message_id, "action": event.action}
    else:
        raise TypeError("unsupported event contract")
    return (MemoryContent(source.kind + " experience", data),
            MemoryProvenance(source, task, execution, correlation, stamp))
