"""Domain-specific errors for team formation and adaptation."""


class SelfOrganizationError(RuntimeError):
    pass


class TeamNotFoundError(SelfOrganizationError):
    pass


class InvalidTeamStateError(SelfOrganizationError):
    pass


class InvalidReorganizationError(SelfOrganizationError):
    pass


class IneligibleAgentError(SelfOrganizationError):
    pass
