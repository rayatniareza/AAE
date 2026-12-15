"""Nonblocking queue operations and async readiness on a single asyncio loop."""
import asyncio
from collections import defaultdict
from typing import Protocol

from .models import MessageEnvelope


class Transport(Protocol):
    def offer(self, envelope: MessageEnvelope) -> bool: ...
    def snapshot(self, agent: str) -> list[MessageEnvelope]: ...
    def remove(self, envelope: MessageEnvelope) -> None: ...
    async def wait(self, agent: str) -> None: ...
    def close(self) -> list[MessageEnvelope]: ...


class InMemoryTransport:
    def __init__(self, capacity: int):
        if capacity < 1:
            raise ValueError("invalid capacity")
        self.capacity = capacity
        self._queues = defaultdict(list)
        self._ready = defaultdict(asyncio.Event)
        self._closed = False

    def offer(self, envelope: MessageEnvelope) -> bool:
        if self._closed:
            raise RuntimeError("transport closed")
        agent = envelope.recipient_id
        queue = self._queues[agent]
        if len(queue) >= self.capacity:
            return False
        queue.append(envelope)
        queue.sort(key=lambda e: -e.priority)
        self._ready[agent].set()
        return True

    def snapshot(self, agent: str) -> list[MessageEnvelope]:
        return self._queues[agent].copy()

    def remove(self, envelope: MessageEnvelope) -> None:
        agent = envelope.recipient_id
        self._queues[agent].remove(envelope)
        if not self._queues[agent]:
            self._ready[agent].clear()

    async def wait(self, agent: str) -> None:
        if not self._closed:
            await self._ready[agent].wait()

    def close(self) -> list[MessageEnvelope]:
        self._closed = True
        pending = [e for queue in self._queues.values() for e in queue]
        self._queues.clear()
        for event in self._ready.values():
            event.set()
        return pending
