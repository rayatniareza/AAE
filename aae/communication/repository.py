"""Single-loop storage port with atomic ID reservation and isolated snapshots."""
from copy import deepcopy
from typing import Protocol

from .models import AgentMessage, CommunicationEvent, MessageAcknowledgment, MessageDeliveryReceipt


class MessageRepository(Protocol):
    def insert(self, message: AgentMessage) -> None: ...
    def get(self, mid: str) -> AgentMessage: ...
    def conversation(self, cid: str) -> list[AgentMessage]: ...
    def receipts(self, mid: str) -> dict[str, MessageDeliveryReceipt]: ...
    def save(self, receipt: MessageDeliveryReceipt) -> None: ...
    def acknowledge(self, ack: MessageAcknowledgment) -> None: ...
    def append(self, event: CommunicationEvent) -> None: ...
    def history(self) -> list[CommunicationEvent]: ...


class InMemoryRepository:
    def __init__(self):
        self._messages = {}
        self._receipts = {}
        self._events = []
        self._acks = {}

    def insert(self, message: AgentMessage) -> None:
        if message.message_id in self._messages:
            raise ValueError("duplicate message ID")
        self._messages[message.message_id] = deepcopy(message)
        self._receipts[message.message_id] = {}

    def get(self, mid: str) -> AgentMessage:
        return deepcopy(self._messages[mid])

    def conversation(self, cid: str) -> list[AgentMessage]:
        return [deepcopy(m) for m in self._messages.values() if m.header.conversation_id == cid]

    def receipts(self, mid: str) -> dict:
        return self._receipts[mid].copy()

    def save(self, receipt: MessageDeliveryReceipt) -> None:
        self._receipts[receipt.message_id][receipt.recipient_id] = receipt

    def acknowledge(self, ack: MessageAcknowledgment) -> None:
        self._acks[ack.message_id, ack.agent_id] = ack

    def append(self, event: CommunicationEvent) -> None:
        self._events.append(deepcopy(event))

    def history(self) -> list[CommunicationEvent]:
        return deepcopy(self._events)
