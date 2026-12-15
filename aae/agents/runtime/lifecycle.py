"""Validated runtime lifecycle transitions and event recording."""
from __future__ import annotations

from uuid import uuid4

from aae.models import AgentLifecycleEvent, AgentStatus, utc_now
from .exceptions import InvalidTransitionError


ALLOWED_TRANSITIONS = {
    AgentStatus.CREATED: {AgentStatus.INITIALIZED, AgentStatus.FAILED, AgentStatus.DISABLED},
    AgentStatus.INITIALIZED: {AgentStatus.READY, AgentStatus.FAILED, AgentStatus.DISABLED},
    AgentStatus.READY: {AgentStatus.RUNNING, AgentStatus.PAUSED, AgentStatus.DISABLED},
    AgentStatus.RUNNING: {AgentStatus.PAUSED, AgentStatus.COMPLETED, AgentStatus.FAILED, AgentStatus.DISABLED},
    AgentStatus.PAUSED: {AgentStatus.READY, AgentStatus.RUNNING, AgentStatus.DISABLED},
    AgentStatus.COMPLETED: {AgentStatus.READY, AgentStatus.DISABLED},
    AgentStatus.FAILED: {AgentStatus.READY, AgentStatus.DISABLED},
    AgentStatus.DISABLED: set(),
}


class LifecycleManager:
    def __init__(self) -> None:
        self._events: list[AgentLifecycleEvent] = []

    def transition(self, agent: object, target: AgentStatus, *, actor: str = "runtime", reason: str = "") -> AgentLifecycleEvent:
        current = getattr(agent, "status")
        if current == target:
            raise InvalidTransitionError(f"agent is already {target.value}")
        if target not in ALLOWED_TRANSITIONS.get(current, set()):
            raise InvalidTransitionError(f"invalid lifecycle transition: {current.value} -> {target.value}")
        event = AgentLifecycleEvent(str(uuid4()), getattr(agent, "agent_id"), current, target, utc_now(), actor, reason)
        setattr(agent, "status", target)
        self._events.append(event)
        return event

    def history(self, agent_id: str | None = None) -> list[AgentLifecycleEvent]:
        return [event for event in self._events if agent_id is None or event.agent_id == agent_id]
