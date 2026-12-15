"""Single-loop snapshot storage. Host adapters must isolate reads and writes."""
from copy import deepcopy
from typing import Protocol


class EvaluationRepository(Protocol):
    def put(self, collection: str, key: str, value: object) -> None: ...
    def get(self, collection: str, key: str): ...
    def all(self, collection: str) -> list: ...


class InMemoryRepository:
    def __init__(self):
        self._data = {}

    def put(self, collection, key, value):
        self._data.setdefault(collection, {})[key] = deepcopy(value)

    def get(self, collection, key):
        return deepcopy(self._data[collection][key])

    def all(self, collection):
        return deepcopy(list(self._data.get(collection, {}).values()))
