"""Optional, fail-isolated orchestration hooks."""
from dataclasses import dataclass
from .service import MemoryService


@dataclass
class MemoryIntegration:
    service: MemoryService
    capture: bool = True
    lookup: bool = True

    def references(self, task, agent_id: str) -> list[dict]:
        if not self.lookup:
            return []
        return [{"memory_id": h.record.memory_id, "version": h.record.version}
                for h in self.service.retrieve_for_task(task, agent_id)]

    def completed(self, result):
        if self.capture:
            return self.service.ingest_execution_result(result)
