"""The base for errors that are safe to show the User or their Agent."""


class ServiceError(Exception):
    """A request that was refused or failed. The message is safe to show the User."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
