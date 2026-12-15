"""Local communication example using real team and permission decisions."""
import asyncio

from aae.agents.infrastructure import build_infrastructure
from aae.models import AgentTask
from aae.organization.self_organization import SelfOrganizationEngine
from .service import CommunicationService


async def run_demo() -> dict:
    infra = build_infrastructure()
    org = SelfOrganizationEngine(infra.registry, infra.governance)
    task = AgentTask("coordination", "Research and verify", required_skills={"research": .55, "testing": .85})
    team_id = org.form_team(task).team.team_id
    org.approve_team(team_id, "admin")
    team = org.activate_team(team_id)
    for agent in team.agent_ids:
        for grant in ("comm:send", "comm:receive", "comm:team"):
            infra.registry.change_permission(agent, grant, governance=infra.governance,
                                             actor="admin", approved=True)
    service = CommunicationService(org)
    sender, peer = map(service.client, team.agent_ids[:2])
    direct = await sender.send_to_agent(team.agent_ids[1], {"topic": "notes"}, task_id=task.task_id)
    received, = await peer.receive_messages()
    ack = peer.acknowledge(received.message_id)
    await sender.send_to_team(team_id, {"phase": "review"})
    notice, = await peer.receive_messages()

    async def answer():
        question, = await peer.receive_messages(timeout=1)
        await peer.respond(question.message_id, {"ready": True})

    response, _ = await asyncio.gather(sender.request(team.agent_ids[1], {"ready": "?"}, 2,
                                                     task_id=task.task_id, team_id=team_id), answer())
    try:
        await sender.broadcast({"phase": "review"})
    except PermissionError as exc:
        denial = str(exc)
    else:
        raise AssertionError("unauthorized broadcast succeeded")
    await service.shutdown()
    return {"members": team.agent_ids, "direct": received.to_dict(), "team": notice.to_dict(),
            "ack": ack.to_dict(), "status": sender.get_delivery_status(direct.message_id)[0].status,
            "conversation": sender.get_conversation(response.header.conversation_id).to_dict(),
            "denied": denial, "audit": [e for e in infra.governance.audit_history()
                                       if e["action"].startswith("communication_")]}
