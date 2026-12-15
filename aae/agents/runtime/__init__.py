"""Framework-independent shared agent execution runtime."""

from .base import BaseAgent
from .executor import AgentRuntime

__all__ = ["AgentRuntime", "BaseAgent"]
