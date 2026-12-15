"""Trusted composition root and identity-bound agent interface."""
from __future__ import annotations

import asyncio
import math
from datetime import timedelta
from contextlib import contextmanager
from typing import Callable

from aae.models import utc_now
from .models import (AgentMessage, CommunicationChannel as Channel, CommunicationEvent,
                     CommunicationPolicy, Conversation, MessageAcknowledgment,
                     MessageDeliveryReceipt, MessageEnvelope, MessageHeader, MessagePayload,
                     MessageRecipient, validate_json)
from .repository import InMemoryRepository, MessageRepository
from .router import Router
from .transport import InMemoryTransport, Transport


class CommunicationService:
    """Trusted host creates clients. Agents only receive their bound client."""
    def __init__(self, organization, policy: CommunicationPolicy = CommunicationPolicy(), *,
                 transport: Transport | None = None, repository: MessageRepository | None = None,
                 clock=utc_now):
        self.policy = policy
        self.router = Router(organization, policy)
        self.store = repository or InMemoryRepository()
        self.transport = transport or InMemoryTransport(policy.capacity)
        self.clock = clock
        self.pending: dict[str, asyncio.Future] = {}
        self.closed = asyncio.Event()

    def client(self, agent_id: str, *, scope=None, active=lambda: True) -> CommunicationClient:
        return CommunicationClient(self, agent_id, scope, active)

    def event(self, action: str, actor: str, mid: str, **details) -> None:
        self.store.append(CommunicationEvent(action, actor, mid, details))
        self.router.org.governance.record_communication_event(actor, action, {"message_id": mid, **details})

    def mark(self, env: MessageEnvelope, status: str, attempts: int | None = None) -> None:
        mid, agent = env.message_id, env.recipient_id
        if attempts is None:
            attempts = self.store.receipts(mid)[agent].attempts
        self.store.save(MessageDeliveryReceipt(mid, agent, status, attempts))
        self.event(status, agent, mid, attempts=attempts)

    def expired(self, msg: AgentMessage) -> bool:
        return bool(msg.header.expires_at and self.clock() >= msg.header.expires_at)

    def sweep(self, agent: str) -> list[MessageEnvelope]:
        valid = []
        for env in self.transport.snapshot(agent):
            msg = self.store.get(env.message_id)
            if self.expired(msg):
                status = "expired"
            else:
                try:
                    self.router.sender(msg)
                    self.router.recipient(msg, agent)
                except PermissionError:
                    status = "authorization_rejected"
                else:
                    valid.append(env)
                    continue
            self.transport.remove(env)
            self.mark(env, status)
        return valid

    async def shutdown(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        for env in self.transport.close():
            self.mark(env, "shutdown")
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)


class CommunicationClient:
    def __init__(self, service: CommunicationService, agent: str, scope, active: Callable[[], bool]):
        self.__service = service
        self.__agent = agent
        self.__scope = scope
        self.__active = active

    @contextmanager
    def _guard(self, mid="", *permissions):
        s = self.__service
        try:
            if not self.__active():
                raise PermissionError("outside active Runtime execution")
            s.router.check(self.__agent, set(permissions), self.__scope)
            yield
        except PermissionError:
            s.event("authorization_rejected", self.__agent, mid)
            raise

    def _build(self, channel, target, payload, *, ttl=None, **headers) -> AgentMessage:
        now = self.__service.clock()
        if ttl is not None:
            if not math.isfinite(ttl) or ttl <= 0:
                raise ValueError("TTL must be positive and finite")
            headers["expires_at"] = now + timedelta(seconds=ttl)
        header = MessageHeader(self.__agent, created_at=now, **headers)
        return AgentMessage(header, MessageRecipient(channel, target), MessagePayload(payload))

    async def send_to_agent(self, recipient_id: str, payload, **headers) -> AgentMessage:
        return await self.send_message(self._build(Channel.DIRECT, recipient_id, payload, **headers))

    async def send_to_team(self, team_id: str, payload, **headers) -> AgentMessage:
        return await self.send_message(self._build(Channel.TEAM, team_id, payload, team_id=team_id, **headers))

    async def broadcast(self, payload, **headers) -> AgentMessage:
        return await self.send_message(self._build(Channel.BROADCAST, "*", payload, **headers))

    async def send_message(self, message: AgentMessage) -> AgentMessage:
        if message.header.message_type in ("request", "response") or message.header.reply_to:
            raise ValueError("use request or respond")
        return await self._send(message)

    def _route(self, msg: AgentMessage) -> list[str]:
        s = self.__service
        if s.closed.is_set():
            raise RuntimeError("communication closed")
        validate_json(msg.payload.data)
        validate_json(msg.header.provenance)
        if len(msg.to_json().encode()) > s.policy.max_bytes:
            s.event("size_rejected", self.__agent, msg.message_id)
            raise ValueError("message too large")
        with self._guard(msg.message_id):
            if msg.header.sender_id != self.__agent:
                raise PermissionError("sender mismatch")
            s.router.sender(msg, self.__scope)
            s.event("sender_validated", self.__agent, msg.message_id)
            targets = s.router.resolve(msg)
        s.event("recipients_resolved", self.__agent, msg.message_id,
                channel=msg.recipient.channel.value, recipients=targets)
        try:
            s.store.insert(msg)
        except ValueError:
            s.event("duplicate_rejected", self.__agent, msg.message_id)
            raise
        s.event("message_created", self.__agent, msg.message_id)
        return targets

    async def _send(self, msg: AgentMessage) -> AgentMessage:
        s = self.__service
        targets = self._route(msg)
        msg = s.store.get(msg.message_id)
        for agent in targets:
            env = MessageEnvelope(msg.message_id, agent, msg.header.priority)
            for attempt in range(1, s.policy.retries + 2):
                s.event("delivery_attempt", agent, msg.message_id, attempt=attempt)
                if s.closed.is_set():
                    s.mark(env, "shutdown", attempt)
                    break
                if s.expired(msg):
                    s.mark(env, "expired", attempt)
                    break
                try:
                    with self._guard(msg.message_id):
                        s.router.sender(msg, self.__scope)
                        s.router.recipient(msg, agent)
                except PermissionError:
                    s.mark(env, "authorization_rejected", attempt)
                    break
                s.sweep(agent)
                if s.transport.offer(env):
                    s.mark(env, "queued", attempt)
                    break
                s.mark(env, "queue_full", attempt)
                if attempt <= s.policy.retries:
                    if s.policy.retry_delay:
                        try:
                            await asyncio.wait_for(s.closed.wait(), s.policy.retry_delay)
                        except TimeoutError:
                            pass
                    else:
                        await asyncio.sleep(0)
        return msg

    def get_agent_inbox(self) -> list[AgentMessage]:
        s = self.__service
        with self._guard("", "comm:receive"):
            messages = []
            for env in s.sweep(self.__agent):
                msg = s.store.get(env.message_id)
                s.router.recipient(msg, self.__agent, self.__scope)
                messages.append(msg)
            return messages

    async def receive_messages(self, limit: int = 1, timeout: float = 0) -> list[AgentMessage]:
        if type(limit) is not int or limit < 1 or timeout < 0 or not math.isfinite(timeout):
            raise ValueError("invalid receive limits")
        s = self.__service
        end = asyncio.get_running_loop().time() + timeout
        while not s.closed.is_set():
            messages = self.get_agent_inbox()[:limit]
            if messages:
                for msg in messages:
                    env = MessageEnvelope(msg.message_id, self.__agent, msg.header.priority)
                    s.transport.remove(env)
                    s.mark(env, "delivered")
                return messages
            remaining = end - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(s.transport.wait(self.__agent), remaining)
            except TimeoutError:
                break
        return []

    def get_message(self, message_id: str) -> AgentMessage:
        s = self.__service
        with self._guard(message_id):
            msg = s.store.get(message_id)
            if msg.header.sender_id == self.__agent:
                s.router.sender(msg, self.__scope)
            else:
                receipt = s.store.receipts(message_id).get(self.__agent)
                if not receipt or receipt.status not in ("delivered", "acknowledged"):
                    raise PermissionError("message unavailable")
                s.router.recipient(msg, self.__agent, self.__scope)
            return msg

    def get_conversation(self, conversation_id: str) -> Conversation:
        visible = []
        for msg in self.__service.store.conversation(conversation_id):
            try:
                visible.append(self.get_message(msg.message_id))
            except PermissionError:
                continue
        if not visible:
            raise PermissionError("conversation unavailable")
        return Conversation(conversation_id, tuple(visible))

    def get_delivery_status(self, message_id: str) -> list[MessageDeliveryReceipt]:
        msg = self.get_message(message_id)
        s = self.__service
        receipts = s.store.receipts(message_id)
        if msg.header.sender_id != self.__agent:
            return [receipts[self.__agent]]
        for agent, receipt in receipts.items():
            if receipt.status == "queued":
                s.sweep(agent)
        return list(s.store.receipts(message_id).values())

    def acknowledge(self, message_id: str) -> MessageAcknowledgment:
        s = self.__service
        with self._guard(message_id, "comm:receive"):
            msg = self.get_message(message_id)
            receipt = s.store.receipts(message_id).get(self.__agent)
            if not receipt or receipt.status != "delivered":
                raise PermissionError("acknowledgment requires a delivered message")
            ack = MessageAcknowledgment(message_id, self.__agent)
            s.store.acknowledge(ack)
            s.mark(MessageEnvelope(message_id, self.__agent, msg.header.priority), "acknowledged")
            return ack

    async def request(self, recipient_id: str, payload, timeout: float, **headers) -> AgentMessage:
        s = self.__service
        msg = self._build(Channel.DIRECT, recipient_id, payload, ttl=timeout,
                          message_type="request", **headers)
        mid = msg.message_id
        if mid in s.pending or msg.header.reply_to:
            raise ValueError("invalid or duplicate request")
        # A failed reservation must never remove an earlier sender's queued envelope.
        try:
            s.store.get(mid)
        except KeyError:
            pass
        else:
            s.event("duplicate_rejected", self.__agent, mid)
            raise ValueError("duplicate message ID")
        with self._guard(mid, "comm:receive"):
            future = asyncio.get_running_loop().create_future()
            s.pending[mid] = future
            try:
                async with asyncio.timeout(timeout):
                    await self._send(msg)
                    if s.store.receipts(mid)[recipient_id].status != "queued":
                        raise RuntimeError("request could not be queued")
                    response = await future
                    if response is None:
                        raise RuntimeError("communication closed")
                    with self._guard(response.message_id):
                        s.router.recipient(response, self.__agent, self.__scope)
                        s.router.sender(response)
                    return response
            except TimeoutError:
                s.event("request_timeout", self.__agent, mid)
                raise
            finally:
                s.pending.pop(mid, None)
                for env in s.transport.snapshot(recipient_id):
                    if env.message_id == mid:
                        s.transport.remove(env)
                        s.mark(env, "expired")

    async def respond(self, request_message_id: str, payload) -> AgentMessage:
        s = self.__service
        mid = request_message_id
        with self._guard(mid, "comm:receive"):
            future = s.pending.get(mid)
            if future is None or future.done():
                s.event("response_rejected", self.__agent, mid)
                raise ValueError("request unknown, expired or already answered")
            original = self.get_message(mid)
            h = original.header
            if (original.recipient.target != self.__agent or s.expired(original)
                    or s.store.receipts(mid)[self.__agent].status not in ("delivered", "acknowledged")):
                raise PermissionError("invalid response")
            s.router.sender(original)
            msg = self._build(Channel.DIRECT, h.sender_id, payload, message_type="response",
                              conversation_id=h.conversation_id, correlation_id=h.correlation_id,
                              task_id=h.task_id, execution_id=h.execution_id, team_id=h.team_id,
                              provenance=h.provenance, reply_to=mid, expires_at=h.expires_at)
            self._route(msg)
            env = MessageEnvelope(msg.message_id, h.sender_id, msg.header.priority)
            s.event("delivery_attempt", h.sender_id, msg.message_id, attempt=1)
            s.mark(env, "delivered", 1)
            future.set_result(s.store.get(msg.message_id))
            s.event("response_delivered", self.__agent, msg.message_id, request_id=mid,
                    task_id=h.task_id, execution_id=h.execution_id, correlation_id=h.correlation_id)
            return msg
