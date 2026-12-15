"""Resolve authoritative identities and current channel membership."""
from aae.models import AgentStatus
from aae.organization.self_organization.exceptions import TeamNotFoundError
from aae.organization.self_organization.models import TeamStatus
from .models import AgentMessage, CommunicationChannel as Channel


class Router:
    def __init__(self, organization, policy):
        self.org = organization
        self.policy = policy

    def check(self, agent: str, permissions: set[str], scope=None) -> None:
        try:
            profile = self.org.registry.get(agent)
        except KeyError as exc:
            raise PermissionError("unknown agent") from exc
        if (profile.status != AgentStatus.ACTIVE or profile.metadata.get("available") is False
                or profile.metadata.get("availability", "available") != "available"):
            raise PermissionError("agent unavailable")
        self.org.governance.require_communication(agent, permissions, scope)

    def members(self, team_id: str) -> list[str]:
        try:
            team = self.org.get_team(team_id)
        except TeamNotFoundError as exc:
            raise PermissionError("unknown team") from exc
        if team.status != TeamStatus.ACTIVE:
            raise PermissionError("inactive team")
        return team.agent_ids

    def sender(self, msg: AgentMessage, scope=None) -> None:
        h, dest = msg.header, msg.recipient
        grants = {"comm:send"}
        if dest.channel == Channel.BROADCAST:
            if h.team_id:
                raise PermissionError("use a team channel")
            grants.add("comm:broadcast")
        if dest.channel == Channel.TEAM and h.team_id != dest.target:
            raise PermissionError("invalid team scope")
        if h.team_id:
            grants.add("comm:team")
            if h.sender_id not in self.members(h.team_id):
                raise PermissionError("sender outside team")
        if h.message_type in self.policy.restricted_types:
            grants.add("comm:restricted")
        self.check(h.sender_id, grants, scope)

    def recipient(self, msg: AgentMessage, agent: str, scope=None) -> None:
        dest = msg.recipient
        grants = {"comm:receive"}
        if dest.channel == Channel.DIRECT and dest.target != agent:
            raise PermissionError("wrong recipient")
        if msg.header.team_id:
            grants.add("comm:team")
            if agent not in self.members(msg.header.team_id):
                raise PermissionError("recipient outside team")
        if dest.channel == Channel.BROADCAST:
            targets = self.policy.broadcast_targets
            if targets is not None and agent not in targets:
                raise PermissionError("outside broadcast scope")
        if msg.header.message_type in self.policy.restricted_types:
            grants.add("comm:restricted")
        self.check(agent, grants, scope)

    def resolve(self, msg: AgentMessage) -> list[str]:
        dest = msg.recipient
        if dest.channel == Channel.DIRECT:
            self.recipient(msg, dest.target)
            return [dest.target]
        candidates = (self.members(dest.target) if dest.channel == Channel.TEAM else
                      [p.agent_id for p in self.org.registry.list_active()])
        targets = []
        for agent in sorted(set(candidates) - {msg.header.sender_id}):
            try:
                self.recipient(msg, agent)
            except PermissionError:
                continue
            targets.append(agent)
        if not targets:
            raise PermissionError("no eligible recipients")
        return targets
