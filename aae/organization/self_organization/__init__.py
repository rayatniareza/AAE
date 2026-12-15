"""Capability-driven, governed team formation and adaptation."""

from .engine import SelfOrganizationEngine
from .models import FormationConstraints, TaskRequirements, Team, TeamEvaluation, TeamFormationResult
from .policies import SelfOrganizationPolicy

__all__ = ["SelfOrganizationEngine", "SelfOrganizationPolicy", "FormationConstraints",
           "TaskRequirements", "Team", "TeamEvaluation", "TeamFormationResult"]
