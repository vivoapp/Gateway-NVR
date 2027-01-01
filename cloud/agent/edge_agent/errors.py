"""Errors with a message for the person running the agent. None of them ever contains key material."""


class AgentError(Exception):
    @property
    def full(self) -> str:
        """For a log line: may hold more than the text, which stays the same for the same problem."""
        return str(self)


class ConfigError(AgentError):
    pass


class StateError(AgentError):
    """The state folder or a file in it cannot be used."""


class IdentityUnreadable(StateError):
    """There is an identity record, but its content is damaged. This is not a new gateway."""


class KeyUnavailable(AgentError):
    """The key file is missing, unreadable, damaged or not the key it should be."""


class KeyMissing(AgentError):
    """This gateway has an identity but no usable key: an admin has to register it again."""


class AlreadyEnrolled(AgentError):
    pass


class Unreachable(AgentError):
    """No usable answer: no network, no server, or a server that is broken."""


class ApiError(AgentError):
    """Vivo Control answered with an error code."""

    def __init__(self, code: str, status: int, server_time: float | None = None, correlation_id: str | None = None):
        super().__init__(f"{code} (HTTP {status})")
        self.code = code
        self.status = status
        self.server_time = server_time
        self.correlation_id = correlation_id

    @property
    def full(self) -> str:
        return f"{self}, correlation_id {self.correlation_id}" if self.correlation_id else str(self)


class Refused(AgentError):
    """The key is revoked or the gateway is disabled. The key is kept; it may be allowed again."""


class KeyChanged(AgentError):
    """This gateway has a newer key than the one that opened the connection: connect again with it."""


class ConnectionLost(AgentError):
    """The connection could not be opened or has ended. A new ticket and a new try are fine."""
