class InvalidRequest(ValueError):
    """The caller can correct the request and send it again."""


class RequestConflict(ValueError):
    """The command conflicts with the current panel or Desktop state."""


class ChatNotFound(ValueError):
    """The selected chat is no longer available to the panel."""


class RequestNotFound(KeyError):
    """The request does not exist or does not belong to the supplied chat."""
