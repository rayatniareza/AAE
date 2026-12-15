"""Domain errors raised by task orchestration."""


class OrchestrationError(RuntimeError):
    pass


class TaskNotFoundError(OrchestrationError):
    pass


class InvalidTaskStateError(OrchestrationError):
    pass


class PlanningError(OrchestrationError):
    pass


class TeamNotReadyError(OrchestrationError):
    pass
