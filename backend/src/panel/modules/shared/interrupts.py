"""Control flow when the host stops admitting new effects."""


class RuntimeStopping(BlockingIOError):
    """Leave a durable operation for the next runtime to inspect."""
