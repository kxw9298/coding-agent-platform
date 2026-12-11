"""Error types that decide what happens to a queue message."""


class PlatformError(Exception):
    """Base class for control plane errors."""


class RejectedError(PlatformError):
    """The task will never succeed as submitted (not onboarded, not allowed...).

    The message is acknowledged and the requester is told why.
    """


class RetryableError(PlatformError):
    """A transient problem (capacity, a 5xx, a sandbox not ready).

    The message is not acknowledged, so Pub/Sub redelivers it with backoff and
    moves it to the dead-letter topic after the configured number of attempts.
    """


class CapacityExceededError(RetryableError):
    """The team already has its maximum number of runs in flight."""
