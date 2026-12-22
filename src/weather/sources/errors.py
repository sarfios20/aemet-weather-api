"""The ways a source can fail, by what the caller should do about it."""


class SourceError(Exception):
    """The source sent something we do not understand. Retrying will not help."""


class SourceUnavailable(SourceError):
    """A temporary failure. It is worth retrying."""


class RateLimited(SourceError):
    """Too many requests. Stop calling this provider for a while."""


class InvalidCredentials(SourceError):
    """The key is not valid. No request will work until someone changes it."""
