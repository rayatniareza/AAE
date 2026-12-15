"""In-memory agent catalog with lifecycle controls and an append-only audit log.

The storage-facing API is deliberately small so a durable repository can replace it later.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from aae.models import AgentCapability, AgentProfile, AgentStatus, utc_now


@dataclass(frozen=True)
class RegistryEvent:
    action: str
    agent_id: str
    actor: str
    occurred_at: datetime
    details: dict[str, Any]


class AgentRegistry:
    """Central identity and lifecycle registry; testing agents are never operational."""
    _UPDATABLE = {"name", "role", "description", "skills", "capabilities", "tools", "origin", "metadata"}

    def __init__(self) -> None:
        self._agents: dict[str, AgentProfile] = {}
        self._audit: list[RegistryEvent] = []

    def register(self, agent: AgentProfile, *, actor: str = "system") -> AgentProfile:
        if agent.agent_id in self._agents:
            raise ValueError(f"agent already registered: {agent.agent_id}")
        profile = deepcopy(agent)
        profile.status = self._status(profile.status)
        self._validate(profile)
        self._agents[profile.agent_id] = profile
        self._record("registered", profile.agent_id, actor, {"version": profile.version, "status": profile.status.value})
        return deepcopy(profile)

    def get(self, agent_id: str) -> AgentProfile:
        try:
            return deepcopy(self._agents[agent_id])
        except KeyError as exc:
            raise KeyError(f"unknown agent: {agent_id}") from exc

    def find(self, *, skills: Iterable[str] = (), capabilities: Iterable[str] = (), statuses: Iterable[AgentStatus | str] | None = None, role: str | None = None, operational_only: bool = True) -> list[AgentProfile]:
        wanted_skills, wanted_caps = set(skills), set(capabilities)
        allowed_status = {self._status(s) for s in statuses} if statuses is not None else None
        result = []
        for agent in self._agents.values():
            if operational_only and agent.status != AgentStatus.ACTIVE:
                continue
            if allowed_status is not None and agent.status not in allowed_status:
                continue
            if role is not None and agent.role != role:
                continue
            if not wanted_skills.issubset(agent.skills):
                continue
            known_caps = {cap.name for cap in agent.capabilities}
            if not wanted_caps.issubset(known_caps):
                continue
            result.append(deepcopy(agent))
        return result

    def search(self, *, skills: Iterable[str] = (), capabilities: Iterable[str] = (), **kwargs: Any) -> list[AgentProfile]:
        return self.find(skills=skills, capabilities=capabilities, **kwargs)

    def list_active(self) -> list[AgentProfile]:
        return self.find(statuses=[AgentStatus.ACTIVE], operational_only=False)

    def list_by_status(self, status: AgentStatus | str) -> list[AgentProfile]:
        return self.find(statuses=[status], operational_only=False)

    def list_by_role(self, role: str) -> list[AgentProfile]:
        return self.find(role=role, operational_only=False)

    def all(self) -> list[AgentProfile]:
        return [deepcopy(agent) for agent in self._agents.values()]

    def update_metadata(self, agent_id: str, changes: dict[str, Any], *, actor: str = "system") -> AgentProfile:
        forbidden = set(changes) - self._UPDATABLE
        if forbidden:
            raise ValueError(f"fields cannot be changed through metadata update: {sorted(forbidden)}")
        profile = self._agents[agent_id]
        candidate = deepcopy(profile)
        for key, value in changes.items():
            setattr(candidate, key, value)
        candidate.last_activity_at = utc_now()
        self._validate(candidate)
        self._agents[agent_id] = candidate
        self._record("metadata_updated", agent_id, actor, {"fields": sorted(changes)})
        return deepcopy(candidate)

    def bump_version(self, agent_id: str, *, actor: str = "system") -> AgentProfile:
        profile = self._agents[agent_id]
        profile.version += 1
        profile.version_history.append(profile.version)
        profile.last_activity_at = utc_now()
        self._record("version_bumped", agent_id, actor, {"version": profile.version})
        return deepcopy(profile)

    def activate(self, agent_id: str, *, actor: str, validation_approved: bool = False) -> AgentProfile:
        return self._set_status(agent_id, AgentStatus.ACTIVE, actor=actor, validation_approved=validation_approved)

    def deactivate(self, agent_id: str, *, actor: str, reason: str = "") -> AgentProfile:
        return self._set_status(agent_id, AgentStatus.DISABLED, actor=actor, reason=reason, validation_approved=True)

    def archive(self, agent_id: str, *, actor: str, reason: str = "") -> AgentProfile:
        return self._set_status(agent_id, AgentStatus.ARCHIVED, actor=actor, reason=reason, validation_approved=True)

    def record_evaluation(self, agent_id: str, evaluation: dict[str, Any], *, actor: str = "evaluator") -> None:
        score = evaluation.get("score")
        if score is not None and not 0 <= float(score) <= 1:
            raise ValueError("evaluation score must be in [0, 1]")
        self._agents[agent_id].evaluation_history.append(deepcopy(evaluation))
        self._record("evaluation_recorded", agent_id, actor, {"score": score})

    def record_activity(self, agent_id: str, occurred_at: datetime | None = None) -> None:
        self._agents[agent_id].last_activity_at = occurred_at or utc_now()

    def record_factory_event(self, agent_id: str, action: str, *, actor: str, details: dict[str, Any] | None = None) -> None:
        self._record(f"factory_{action}", agent_id, actor, details or {})

    def change_permission(self, agent_id: str, permission: str, *, governance: Any, actor: str, approved: bool, revoke: bool = False) -> AgentProfile:
        profile = self._agents[agent_id]
        if revoke:
            governance.revoke(profile, permission, actor_id=actor, approved=approved)
            action = "permission_revoked"
        else:
            governance.grant(profile, permission, actor_id=actor, approved=approved)
            action = "permission_granted"
        self._record(action, agent_id, actor, {"permission": permission, "approved": approved})
        return deepcopy(profile)

    def audit_history(self, agent_id: str | None = None) -> list[RegistryEvent]:
        return [event for event in self._audit if agent_id is None or event.agent_id == agent_id]

    def _set_status(self, agent_id: str, status: AgentStatus, *, actor: str, reason: str = "", validation_approved: bool = False) -> AgentProfile:
        profile = self._agents[agent_id]
        if profile.status == AgentStatus.ARCHIVED:
            raise ValueError("archived agents cannot change lifecycle state")
        if profile.status == AgentStatus.TESTING and status == AgentStatus.ACTIVE and not validation_approved:
            raise PermissionError("testing agents require explicit validation approval before activation")
        if status == AgentStatus.ACTIVE and profile.status == AgentStatus.DISABLED and not validation_approved:
            raise PermissionError("reactivating a disabled agent requires approval")
        previous = profile.status
        profile.status = status
        profile.last_activity_at = utc_now()
        self._record("status_changed", agent_id, actor, {"from": previous.value, "to": status.value, "reason": reason})
        return deepcopy(profile)

    def _record(self, action: str, agent_id: str, actor: str, details: dict[str, Any]) -> None:
        self._audit.append(RegistryEvent(action, agent_id, actor, utc_now(), deepcopy(details)))

    @staticmethod
    def _status(status: AgentStatus | str) -> AgentStatus:
        try:
            return status if isinstance(status, AgentStatus) else AgentStatus(status.lower())
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"invalid agent status: {status}") from exc

    @staticmethod
    def _validate(agent: AgentProfile) -> None:
        if not agent.agent_id or not agent.name or not agent.role:
            raise ValueError("agent id, name, and role are required")
        if agent.version < 1:
            raise ValueError("agent version must be positive")
        if not agent.skills or any(not skill or not 0 <= value <= 1 for skill, value in agent.skills.items()):
            raise ValueError("skills must be non-empty values in [0, 1]")
        if not 0 <= agent.quality <= 1 or not 0 <= agent.reliability <= 1 or agent.cost < 0:
            raise ValueError("quality/reliability must be in [0, 1] and cost non-negative")
        if not isinstance(agent.status, AgentStatus):
            agent.status = AgentStatus(agent.status)
        for capability in agent.capabilities:
            if not isinstance(capability, AgentCapability):
                raise ValueError("capabilities must be AgentCapability values")
