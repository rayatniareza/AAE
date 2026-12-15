"""Typed errors for governed creation and lifecycle operations."""


class AgentFactoryError(RuntimeError):
    pass


class DuplicateCreationError(AgentFactoryError):
    pass


class InvalidCreationStateError(AgentFactoryError):
    pass


class CandidateNotFoundError(AgentFactoryError):
    pass


class AgentBuildError(AgentFactoryError):
    pass
