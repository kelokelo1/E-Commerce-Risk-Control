"""统一错误模型：错误必须可定位、可分类、可追踪，禁止吞错后返回 Pass。"""
from __future__ import annotations

from typing import Any


class RiskError(Exception):
    """业务异常基类。"""

    code = "RISK_ERROR"
    http_status = 400
    retryable = False

    def __init__(self, message: str, *, detail: Any = None, trace_id: str | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.trace_id = trace_id

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "detail": self.detail,
                "retryable": self.retryable,
                "traceId": self.trace_id,
            }
        }


class ValidationFailure(RiskError):
    code = "EVENT_VALIDATION_FAILED"
    http_status = 422


class UnsupportedEventType(RiskError):
    code = "UNSUPPORTED_EVENT_TYPE"
    http_status = 422


class IdempotencyConflict(RiskError):
    code = "IDEMPOTENCY_CONFLICT"
    http_status = 409


class AuthError(RiskError):
    code = "UNAUTHENTICATED"
    http_status = 401


class PermissionDenied(RiskError):
    code = "PERMISSION_DENIED"
    http_status = 403


class NotFound(RiskError):
    code = "NOT_FOUND"
    http_status = 404


class Conflict(RiskError):
    code = "CONFLICT"
    http_status = 409


class DependencyUnavailable(RiskError):
    code = "DEPENDENCY_UNAVAILABLE"
    http_status = 503
    retryable = True


class CaseStateError(Conflict):
    code = "CASE_STATE_INVALID"


class DisposalFailed(RiskError):
    code = "DISPOSAL_FAILED"
    http_status = 502
    retryable = True


class LLMNotConfigured(RiskError):
    code = "LLM_NOT_CONFIGURED"
    http_status = 503


class LLMFailure(RiskError):
    code = "LLM_CALL_FAILED"
    http_status = 502
    retryable = True
