from __future__ import annotations

from typing import Any


class AgentError(Exception):
    status_code = 500
    code = "INTERNAL"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
        status_code: int | None = None,
        details: Any = None,
    ):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        if status_code is not None:
            self.status_code = status_code
        self.details = details

    def to_dict(self, trace_id: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "error",
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "trace_id": trace_id,
        }
        if self.details is not None:
            payload["details"] = self.details
        return payload


class AuthError(AgentError):
    status_code = 401
    code = "UNAUTHORIZED"


class BadRequest(AgentError):
    status_code = 400
    code = "INVALID_PAYLOAD"


class Conflict(AgentError):
    status_code = 409
    code = "IDEMPOTENCY_CONFLICT"
    retryable = False


class NotFound(AgentError):
    status_code = 404
    code = "NOT_FOUND"


class ToolDenied(AgentError):
    status_code = 403
    code = "TOOL_DENIED"


class ModelError(AgentError):
    status_code = 502
    code = "MODEL_ERROR"
    retryable = True


class DeadlineExceeded(AgentError):
    status_code = 504
    code = "DEADLINE_EXCEEDED"
    retryable = True