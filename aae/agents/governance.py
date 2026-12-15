"""Centralized permission checks. Agents cannot alter this policy themselves."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any, Iterable
from uuid import uuid4

from aae.models import AgentProfile, AgentStatus, utc_now


class GovernanceManager:
    def __init__(self, registry: Any | None = None, *, allowed_permissions: Iterable[str] = (
            "local_compute", "memory:read", "memory:write", "memory:restricted", "comm:send", "comm:receive",
            "comm:team", "comm:broadcast", "comm:restricted", "evaluation:read", "evaluation:request",
            "evaluation:submit", "evolution:propose"),
            allowed_tools: Iterable[str] = ("search", "calculator"),
            authorized_approvers: Iterable[str] = ("governance", "admin")) -> None:
        self._permissions: dict[str, set[str]] = {}
        self._audit: list[dict[str, Any]] = []
        self._registry = registry
        self._allowed_permissions = set(allowed_permissions)
        self._allowed_tools = set(allowed_tools)
        self._authorized_approvers = set(authorized_approvers)

    def register_profile(self, profile: AgentProfile) -> None:
        # Explicit profile grants only. Unknown agents receive no permissions.
        self._permissions[profile.agent_id] = set(profile.permissions)

    def permissions_for(self, agent_id: str) -> frozenset[str]:
        return frozenset(self._permissions.get(agent_id, set()))

    def validate_requested_permissions(self, permissions: Iterable[str], tools: Iterable[str], *, template_tools: Iterable[str] = ()) -> list[str]:
        """Return policy violations without granting anything."""
        tool_set, template_tool_set = set(tools), set(template_tools)
        errors: list[str] = []
        for tool in sorted(tool_set):
            if tool not in template_tool_set:
                errors.append(f"tool is not permitted by selected template: {tool}")
            if tool not in self._allowed_tools:
                errors.append(f"tool is not allowed by governance policy: {tool}")
        for permission in sorted(set(permissions)):
            if permission in self._allowed_permissions:
                continue
            if permission.startswith("tool:"):
                tool = permission.removeprefix("tool:")
                if tool not in tool_set:
                    errors.append(f"tool permission has no matching permitted tool: {permission}")
                elif tool not in self._allowed_tools:
                    errors.append(f"tool permission is not allowed by governance policy: {permission}")
                elif tool not in template_tool_set:
                    errors.append(f"tool permission is not allowed by selected template: {permission}")
            else:
                errors.append(f"permission is not allowed by governance policy: {permission}")
        return errors

    def grant(self, profile: AgentProfile, permission: str, *, actor_id: str, approved: bool = False) -> None:
        if actor_id == profile.agent_id:
            self._record("permission_denied", profile.agent_id, actor_id, {"permission": permission, "reason": "self_authorization_forbidden"})
            raise PermissionError("agents cannot grant permissions to themselves")
        if not approved or actor_id not in self._authorized_approvers:
            self._record("permission_denied", profile.agent_id, actor_id, {"permission": permission, "reason": "authorized_governance_approval_required"})
            raise PermissionError("permission grants require approval from an authorized governance actor")
        violations = self.validate_requested_permissions([permission], profile.tools, template_tools=self._allowed_tools)
        if violations:
            self._record("permission_denied", profile.agent_id, actor_id, {"permission": permission, "reason": violations[0]})
            raise PermissionError(violations[0])
        self._permissions.setdefault(profile.agent_id, set()).add(permission)
        profile.permissions = frozenset(self._permissions[profile.agent_id])
        self._record("permission_granted", profile.agent_id, actor_id, {"permission": permission, "approved": True})

    def revoke(self, profile: AgentProfile, permission: str, *, actor_id: str, approved: bool = False) -> None:
        if actor_id == profile.agent_id or not approved or actor_id not in self._authorized_approvers:
            self._record("permission_denied", profile.agent_id, actor_id, {"permission": permission, "reason": "approval_required_or_self_change"})
            raise PermissionError("permission changes require an authorized external governance actor")
        self._permissions.setdefault(profile.agent_id, set()).discard(permission)
        profile.permissions = frozenset(self._permissions[profile.agent_id])
        self._record("permission_revoked", profile.agent_id, actor_id, {"permission": permission, "approved": True})

    def approve_creation(self, candidate_id: str, *, approver_id: str, origin_agent_id: str | None = None) -> None:
        if approver_id == origin_agent_id:
            self._record("creation_approval_denied", candidate_id, approver_id, {"reason": "self_approval_forbidden"})
            raise PermissionError("an agent cannot approve its own creation")
        if approver_id not in self._authorized_approvers:
            self._record("creation_approval_denied", candidate_id, approver_id, {"reason": "unauthorized_approver"})
            raise PermissionError("approver is not authorized by governance policy")
        self._record("creation_approved", candidate_id, approver_id, {"decision": "approved"})

    def reject_creation(self, candidate_id: str, *, approver_id: str, reason: str, origin_agent_id: str | None = None) -> None:
        if approver_id == origin_agent_id or approver_id not in self._authorized_approvers:
            self._record("creation_rejection_denied", candidate_id, approver_id, {"reason": "self_or_unauthorized_decision"})
            raise PermissionError("rejection requires an authorized external governance approver")
        if not reason.strip():
            raise ValueError("a rejection reason is required")
        self._record("creation_rejected", candidate_id, approver_id, {"decision": "rejected", "reason": reason})

    def authorize_organization_decision(self, subject_id: str, *, actor_id: str, decision: str,
                                        initiator_id: str | None = None, details: dict[str, Any] | None = None) -> None:
        if actor_id == initiator_id:
            self._record("organization_decision_denied", subject_id, actor_id,
                         {"decision": decision, "reason": "self_approval_forbidden"})
            raise PermissionError("an initiator cannot approve their own team change")
        if actor_id not in self._authorized_approvers:
            self._record("organization_decision_denied", subject_id, actor_id,
                         {"decision": decision, "reason": "unauthorized_actor"})
            raise PermissionError("team decisions require an authorized governance actor")
        self._record("organization_decision", subject_id, actor_id,
                     {"decision": decision, **(details or {})})

    def record_organization_event(self, subject_id: str, action: str, *, actor_id: str,
                                  details: dict[str, Any] | None = None) -> None:
        self._record(f"organization_{action}", subject_id, actor_id, details or {})

    def authorize_evolution(self, actor: str, excluded: tuple = ()) -> None:
        if actor in excluded or actor not in self._authorized_approvers:
            raise PermissionError("independent governance approval required")

    def record_evaluation_event(self, actor: str, action: str, details: dict) -> None:
        self._record("evaluation_" + action, actor, actor, details)

    def require_memory_review(self, actor: str, excluded: tuple = ()) -> None:
        if actor in excluded or actor not in self._authorized_approvers:
            raise PermissionError("independent governance actor required")

    def require_memory(self, agent: str, operation: str, scope=None) -> None:
        grants = self.permissions_for(agent)
        if scope is not None:
            grants &= scope
        if "memory:" + operation not in grants:
            raise PermissionError("memory permission denied")

    def record_memory_event(self, actor: str, action: str, details: dict) -> None:
        self._record("memory_" + action, actor, actor, details)

    def require_communication(self, agent_id: str, permissions: set[str],
                              scope: frozenset[str] | None = None) -> None:
        grants = self.permissions_for(agent_id)
        if scope is not None:
            grants &= scope
        if not permissions <= grants:
            raise PermissionError("communication permission denied")

    def record_communication_event(self, actor: str, action: str, details: dict) -> None:
        self._record("communication_" + action, actor, actor, details)

    def authorize_tool(self, profile: AgentProfile, tool: str) -> bool:
        current = self._registry.get(profile.agent_id) if self._registry is not None else profile
        allowed = (current.status == AgentStatus.ACTIVE and tool in current.tools
                   and f"tool:{tool}" in self.permissions_for(profile.agent_id))
        if not allowed:
            self._record("tool_access_denied", profile.agent_id, profile.agent_id, {"tool": tool})
        return allowed

    def require_tool(self, profile: AgentProfile, tool: str) -> None:
        if not self.authorize_tool(profile, tool):
            raise PermissionError(f"tool access not explicitly granted: {tool}")

    def audit_history(self) -> list[dict[str, Any]]:
        return deepcopy(self._audit)

    def _record(self, action: str, agent_id: str, actor: str, details: dict[str, Any]) -> None:
        self._audit.append({"event_id": str(uuid4()), "action": action, "agent_id": agent_id,
                            "actor": actor, "occurred_at": utc_now().isoformat(), "details": deepcopy(details)})
