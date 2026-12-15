"""Governed agent creation pipeline.

`AgentFactory.propose()` remains available for the original experiment API. New
infrastructure code should use `create_agent()` and the approval workflow.
"""
from __future__ import annotations

from .models import CreationProposal
from .service import AgentFactory, GovernedAgentFactory


__all__ = ["AgentFactory", "GovernedAgentFactory", "CreationProposal"]
