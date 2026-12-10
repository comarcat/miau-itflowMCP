"""Error codes and exceptions shared by every module (frozen contract).

Rule: ``AppError.message`` is always a text written by this project. It never
contains an upstream response body, a secret, a token, a path or a traceback.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable, machine-readable error codes returned to agents."""

    INVALID_INPUT = "invalid_input"
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    PRECONDITION_FAILED = "precondition_failed"
    OPERATION_MISMATCH = "operation_mismatch"
    OPERATION_IN_PROGRESS = "operation_in_progress"
    OUTCOME_UNKNOWN = "outcome_unknown"
    UPSTREAM_REJECTED = "upstream_rejected"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    RATE_LIMITED = "rate_limited"
    UNSUPPORTED = "unsupported"
    INTERNAL = "internal"


class AppError(Exception):
    """Base error. Safe to show to an agent as ``code`` plus ``message``.

    Args:
        code: Machine-readable code.
        message: Own, safe text. Never upstream content, secrets or traces.
        retryable: True if the caller may repeat the same request later.
    """

    def __init__(self, code: ErrorCode, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def __str__(self) -> str:
        return self.message

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code.value!r}, retryable={self.retryable})"


class UpstreamRejected(AppError):
    """ITFlow did **not** write anything. This is known for certain.

    Typical sources: connection failure before the request was sent (retryable),
    HTTP 429 (retryable, ``rate_limited``), HTTP 400/401/403/404/405 or
    ``success: "False"`` (final).
    """

    def __init__(
        self,
        code: ErrorCode = ErrorCode.UPSTREAM_REJECTED,
        message: str = "ITFlow rejected the request.",
        retryable: bool = False,
    ) -> None:
        super().__init__(code, message, retryable)


class UpstreamUncertain(AppError):
    """ITFlow may have written. The outcome is unknown and is never retryable.

    Typical sources: timeout or connection cut after connecting, 3xx, 5xx, invalid
    JSON in the response to a POST.
    """

    def __init__(self, message: str = "The outcome of the write is unknown.") -> None:
        super().__init__(ErrorCode.OUTCOME_UNKNOWN, message, retryable=False)
