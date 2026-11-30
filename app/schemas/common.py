"""Shared response models and the common error responses used in OpenAPI."""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class FieldError(BaseModel):
    field: str = Field(examples=["file"])
    message: str = Field(examples=["File exceeds the 25 MB limit."])
    type: str | None = Field(default=None, examples=["value_error"])


class ErrorDetail(BaseModel):
    code: str = Field(examples=["FILE_TOO_LARGE"])
    message: str = Field(examples=["File exceeds the 25 MB limit for this project."])
    request_id: str = Field(examples=["req_01JC9Z3M8XQ4T7V6B5N2K1H0GD"])
    field: str | None = None
    details: dict[str, Any] | None = None
    errors: list[FieldError] | None = None


class ErrorEnvelope(BaseModel):
    """The only error shape the API emits."""

    error: ErrorDetail


class Page(BaseModel, Generic[T]):
    """Offset-paginated list envelope (``docs/api-capabilities.md`` §2.4)."""

    count: int
    next: str | None = None
    previous: str | None = None
    results: list[T]


class HealthStatus(BaseModel):
    status: str = Field(examples=["ok"])
    version: str = Field(examples=["0.1.0"])
    checks: dict[str, dict[str, Any]] = Field(default_factory=dict)


COMMON_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorEnvelope, "description": "Bad request or domain validation failure"},
    401: {"model": ErrorEnvelope, "description": "Missing, expired or invalid credentials"},
    403: {"model": ErrorEnvelope, "description": "Authenticated but not permitted"},
    404: {"model": ErrorEnvelope, "description": "Not found or not visible to the caller"},
    409: {"model": ErrorEnvelope, "description": "Conflict with the current resource state"},
    422: {"model": ErrorEnvelope, "description": "Well-formed but semantically invalid"},
    500: {"model": ErrorEnvelope, "description": "Unexpected server error"},
}
