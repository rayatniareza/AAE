from __future__ import annotations

from aae.models import Experience, Mission


class CollectiveMemory:
    def __init__(self) -> None:
        self._items: list[Experience] = []

    def add(self, experience: Experience) -> None:
        self._items.append(experience)

    def retrieve(self, mission: Mission, limit: int = 5) -> list[Experience]:
        def rank(item: Experience) -> tuple[float, str]:
            skills = set(mission.required_skills) | set(item.task_signature)
            sim = sum(min(mission.required_skills.get(s, 0), item.task_signature.get(s, 0)) for s in skills) / max(sum(mission.required_skills.values()), 1.0)
            return (sim * (0.5 + 0.5 * item.score) * (1.0 if item.verified else 0.5), item.mission_id)
        return sorted(self._items, key=rank, reverse=True)[:limit]

    def all(self) -> list[Experience]:
        return list(self._items)
