"""Typed errors raised by the runtime boundary."""


class AgentRuntimeError(RuntimeError):
    """Base class for runtime failures."""


class InvalidTransitionError(AgentRuntimeError):
    pass


class AgentDisabledError(AgentRuntimeError):
    pass


class AgentExecutionTimeout(AgentRuntimeError):
    pass
