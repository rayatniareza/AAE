"""Version snapshots and audit events for a single writer."""
from copy import deepcopy
from typing import Protocol

from .models import MemoryRecord, MemoryLifecycleEvent


class MemoryRepository(Protocol):
    def save(self, record: MemoryRecord) -> None: ...
    def get(self, mid: str, version: int | None = None) -> MemoryRecord: ...
    def current(self) -> list[MemoryRecord]: ...
    def append(self, event: MemoryLifecycleEvent) -> None: ...
    def history(self, mid: str) -> list[MemoryLifecycleEvent]: ...


class InMemoryRepository:
    def __init__(self):
        self._records = {}
        self._events = []

    def save(self, record: MemoryRecord) -> None:
        self._records.setdefault(record.memory_id, {})[record.version] = deepcopy(record)

    def get(self, mid: str, version: int | None = None) -> MemoryRecord:
        versions = self._records[mid]
        return deepcopy(versions[max(versions) if version is None else version])

    def current(self) -> list[MemoryRecord]:
        return [self.get(mid) for mid in self._records]

    def append(self, event: MemoryLifecycleEvent) -> None:
        self._events.append(event)

    def history(self, mid: str) -> list[MemoryLifecycleEvent]:
        return [e for e in self._events if e.memory_id == mid]
