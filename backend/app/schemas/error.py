"""
RepoMind Schemas – Standardized API Error & OpenAPI Contracts (Phase 11)
=========================================================================
Provides a consistent HTTP error envelope (`detail` + `error_code`) compatible
with existing frontend callers (`data.detail`) and Swagger/OpenAPI documentation,
while excluding raw validation `input` values that could echo credentials or tokens.
"""

from typing import Any, Dict, List, Optional, Sequence, Union
from pydantic import BaseModel, Field


class ValidationErrorItem(BaseModel):
    """Sanitized validation error entry (explicitly omits `input` to prevent secret echo)."""

    loc: List[Union[str, int]] = Field(default_factory=list)
    msg: str
    type: str


class ErrorResponse(BaseModel):
    """Uniform API error payload returned across HTTP 4xx and 5xx responses."""

    detail: Union[str, List[ValidationErrorItem]] = Field(
        ...,
        description="Human-readable error message or sanitized field validation list.",
    )
    error_code: str = Field(
        ...,
        description="Machine-readable error identifier (e.g. 'unauthorized', 'rate_limit_exceeded').",
    )


_STATUS_TO_ERROR_CODE: Dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    408: "request_timeout",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limit_exceeded",
    500: "internal_server_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}

_STATUS_DESCRIPTIONS: Dict[int, str] = {
    400: "Bad Request – Invalid query parameters, SSRF rejection, or invalid repository state.",
    401: "Unauthorized – Missing, invalid, or expired JWT Bearer/refresh credentials.",
    403: "Forbidden – Authenticated user account is inactive.",
    404: "Not Found – Requested resource does not exist or is outside user ownership.",
    408: "Request Timeout – Client did not transmit the complete request body within the allowed time.",
    409: "Conflict – Duplicate resource or conflicting concurrent repository/run lock.",
    413: "Payload Too Large – Submitted request body exceeds the maximum allowed size.",
    422: "Unprocessable Entity – Request body or parameter schema validation failed.",
    429: "Too Many Requests – Rate limit exceeded; inspect `Retry-After` and `X-RateLimit-*` headers.",
    500: "Internal Server Error – Unexpected sanitized server failure.",
    502: "Bad Gateway – Upstream GitHub API returned a gateway error.",
    503: "Service Unavailable – Local Ollama, embedding engine, or vector store unavailable.",
    504: "Gateway Timeout – Local Ollama or operation deadline exceeded.",
}


def error_code_for_status(status_code: int) -> str:
    return _STATUS_TO_ERROR_CODE.get(status_code, f"http_{status_code}")


def error_responses(*status_codes: int, include_validation: bool = False) -> Dict[Union[int, str], Dict[str, Any]]:
    """Build consistent OpenAPI `responses=` mappings backed by `ErrorResponse`."""
    codes: List[int] = list(status_codes)
    if include_validation and 422 not in codes:
        codes.append(422)
    out: Dict[Union[int, str], Dict[str, Any]] = {}
    for code in sorted(set(codes)):
        out[code] = {
            "model": ErrorResponse,
            "description": _STATUS_DESCRIPTIONS.get(code, f"HTTP {code} error response."),
        }
    return out


def sse_stream_responses(*error_codes: int, description: Optional[str] = None) -> Dict[Union[int, str], Dict[str, Any]]:
    """Build OpenAPI responses mapping for Server-Sent Events (`text/event-stream`) endpoints."""
    out = error_responses(*error_codes, include_validation=True)
    out[200] = {
        "description": description or "Server-Sent Events stream (`text/event-stream`).",
        "content": {
            "text/event-stream": {
                "schema": {
                    "type": "string",
                    "example": "event: metadata\ndata: {}\n\nevent: token\ndata: {\"token\": \"...\"}\n\nevent: done\ndata: {}\n\n",
                }
            }
        },
    }
    return out


def clean_validation_errors(errors: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Strip submitted `input` values and non-JSON `ctx` objects from FastAPI/Pydantic
    `RequestValidationError.errors()` so passwords, JWTs, or PATs are never echoed back.
    """
    sanitized: List[Dict[str, Any]] = []
    for err in errors:
        raw_loc = err.get("loc") or ()
        loc = [part for part in raw_loc if isinstance(part, (str, int))]
        msg = str(err.get("msg") or "Invalid value.")
        err_type = str(err.get("type") or "value_error")
        sanitized.append(
            {
                "loc": loc,
                "msg": msg,
                "type": err_type,
            }
        )
    return sanitized
