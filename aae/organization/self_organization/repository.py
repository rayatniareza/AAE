"""Replaceable storage abstraction and in-memory team repository."""
from __future__ import annotations

from copy import deepcopy
from typing import Protocol

from .models import ReorganizationProposal, Team


class TeamRepository(Protocol):
    def save_team(self, team: Team) -> None: ...
    def get_team(self, team_id: str) -> Team: ...
    def save_proposal(self, proposal: ReorganizationProposal) -> None: ...
    def get_proposal(self, proposal_id: str) -> ReorganizationProposal: ...


class InMemoryTeamRepository:
    def __init__(self) -> None:
        self._teams: dict[str, Team] = {}
        self._proposals: dict[str, ReorganizationProposal] = {}

    def save_team(self, team: Team) -> None:
        self._teams[team.team_id] = deepcopy(team)

    def get_team(self, team_id: str) -> Team:
        try:
            return deepcopy(self._teams[team_id])
        except KeyError as exc:
            raise KeyError(f"unknown team: {team_id}") from exc

    def save_proposal(self, proposal: ReorganizationProposal) -> None:
        self._proposals[proposal.proposal_id] = deepcopy(proposal)

    def get_proposal(self, proposal_id: str) -> ReorganizationProposal:
        try:
            return deepcopy(self._proposals[proposal_id])
        except KeyError as exc:
            raise KeyError(f"unknown reorganization proposal: {proposal_id}") from exc

    def list_teams(self) -> list[Team]:
        return [deepcopy(team) for team in self._teams.values()]
