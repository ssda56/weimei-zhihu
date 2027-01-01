"""Domain exception types for AI conversation sessions, messages, and reports."""


class AiSessionNotFoundError(LookupError):
    """Requested AI conversation does not exist for this user."""


class AiSessionWoundMismatchError(ValueError):
    """Requested AI conversation belongs to a different wound."""


class AiMessageNotFoundError(LookupError):
    """Requested verified assistant message is not owned by this doctor and wound."""


class AiMessageArchiveUnavailableError(ValueError):
    """Message is not an eligible, complete, snapshot-backed formal report."""


class AiReportNotFoundError(LookupError):
    """Archived AI report does not exist under the requested wound."""
