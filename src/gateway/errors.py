"""Errors that become HTTP answers. They look like Seawall's own, so a client handles one shape."""

from __future__ import annotations


class Problem(Exception):
    """A request that cannot be served."""

    def __init__(self, status: int, code: str, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after

    def body(self) -> dict[str, dict[str, str]]:
        return {"error": {"code": self.code, "message": self.message}}
