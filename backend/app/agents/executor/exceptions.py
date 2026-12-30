class Agent6Error(Exception):
    """Base error with a stable code safe to expose to API clients."""

    code = "AGENT6_ERROR"


class UnknownToolError(Agent6Error):
    code = "UNKNOWN_TOOL"


class ActionValidationError(Agent6Error):
    code = "INVALID_ACTION"


class ActionAuthorizationError(Agent6Error):
    code = "ACTION_FORBIDDEN"


class ActionConflictError(Agent6Error):
    code = "ACTION_CONFLICT"


class ActionNotFoundError(Agent6Error):
    code = "ACTION_NOT_FOUND"


class ApprovalRequired(Agent6Error):
    code = "APPROVAL_REQUIRED"


class DeliveryError(Exception):
    def __init__(self, code: str, *, retryable: bool = False, response_status: int | None = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.response_status = response_status
