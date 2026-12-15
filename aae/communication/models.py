"""Version 1 wire contracts. Only strict JSON values cross the message boundary."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from aae.models import utc_now


def identifier() -> str:
    return str(uuid4())


def validate_json(value: Any) -> None:
    if type(value) in (str, int, bool, type(None)):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            validate_json(item)
        return
    if type(value) is dict and all(type(k) is str for k in value):
        for item in value.values():
            validate_json(item)
        return
    raise ValueError("expected finite JSON values with string keys")


class Wire:
    def to_json(self) -> str:
        def encode(value):
            if isinstance(value, datetime):
                return value.isoformat()
            raise TypeError("unsupported wire value")
        return json.dumps(asdict(self), default=encode, sort_keys=True, allow_nan=False,
                          ensure_ascii=False, separators=(",", ":"))

    def to_dict(self) -> dict:
        return json.loads(self.to_json())


class CommunicationChannel(str, Enum):
    DIRECT = "direct"
    TEAM = "team"
    BROADCAST = "broadcast"


@dataclass(frozen=True)
class MessageRecipient(Wire):
    channel: CommunicationChannel
    target: str

    def __post_init__(self):
        if not isinstance(self.channel, CommunicationChannel) or type(self.target) is not str or not self.target:
            raise ValueError("invalid destination")
        if self.channel == CommunicationChannel.BROADCAST and self.target != "*":
            raise ValueError("broadcast target must be *")


@dataclass(frozen=True)
class MessageHeader(Wire):
    sender_id: str
    message_type: str = "message"
    message_id: str = field(default_factory=identifier)
    conversation_id: str = field(default_factory=identifier)
    correlation_id: str = field(default_factory=identifier)
    created_at: datetime = field(default_factory=utc_now)
    expires_at: datetime | None = None
    task_id: str | None = None
    team_id: str | None = None
    execution_id: str | None = None
    reply_to: str | None = None
    priority: int = 0
    schema: str = "aae.message.v1"
    provenance: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.schema != "aae.message.v1" or type(self.priority) is not int:
            raise ValueError("unsupported schema or priority")
        for value in (self.sender_id, self.message_id, self.message_type, self.conversation_id,
                      self.correlation_id, *(v for v in (self.task_id, self.team_id,
                      self.execution_id, self.reply_to) if v is not None)):
            if type(value) is not str or not value.strip():
                raise ValueError("invalid header identifier")
        for stamp in (self.created_at,) + (() if self.expires_at is None else (self.expires_at,)):
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
                raise ValueError("timestamps must include timezone")
        if type(self.provenance) is not dict:
            raise ValueError("invalid provenance")
        validate_json(self.provenance)


@dataclass(frozen=True)
class MessagePayload(Wire):
    data: Any

    def __post_init__(self):
        validate_json(self.data)


@dataclass(frozen=True)
class AgentMessage(Wire):
    header: MessageHeader
    recipient: MessageRecipient
    payload: MessagePayload

    def __post_init__(self):
        if (type(self.header) is not MessageHeader or type(self.recipient) is not MessageRecipient
                or type(self.payload) is not MessagePayload):
            raise ValueError("expected structured header, recipient and payload")

    @property
    def message_id(self) -> str:
        return self.header.message_id


@dataclass(frozen=True)
class MessageEnvelope(Wire):
    message_id: str
    recipient_id: str
    priority: int


@dataclass(frozen=True)
class MessageDeliveryReceipt(Wire):
    message_id: str
    recipient_id: str
    status: str
    attempts: int
    occurred_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class MessageAcknowledgment(Wire):
    message_id: str
    agent_id: str
    occurred_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class Conversation(Wire):
    conversation_id: str
    messages: tuple[AgentMessage, ...]


@dataclass(frozen=True)
class CommunicationEvent(Wire):
    action: str
    actor: str
    message_id: str
    details: dict
    occurred_at: datetime = field(default_factory=utc_now)
    event_id: str = field(default_factory=identifier)


@dataclass(frozen=True)
class CommunicationPolicy:
    capacity: int = 64
    max_bytes: int = 65536
    retries: int = 0
    retry_delay: float = .01
    broadcast_targets: frozenset[str] | None = None
    restricted_types: frozenset[str] = frozenset({"control"})

    def __post_init__(self):
        if any(type(n) is not int or n < 1 for n in (self.capacity, self.max_bytes)):
            raise ValueError("capacity and size must be positive integers")
        if type(self.retries) is not int or self.retries < 0 or not math.isfinite(self.retry_delay) or self.retry_delay < 0:
            raise ValueError("invalid retry policy")
