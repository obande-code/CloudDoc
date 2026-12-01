"""The API's single error contract.

Every failure — domain, validation, routing, or unexpected — leaves the process as the same
envelope, with a stable machine-readable ``code`` and the ``request_id`` needed to correlate it
with server logs::

    {"error": {"code": "...", "message": "...", "request_id": "req_...", ...}}

The registry below mirrors ``docs/api-capabilities.md`` §5. Codes are append-only within v1.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.middleware import REQUEST_ID_HEADER

logger = logging.getLogger(__name__)

# code -> (HTTP status, default human-readable message)
ERROR_CODES: dict[str, tuple[int, str]] = {
    "NOT_AUTHENTICATED": (401, "Authentication is required."),
    "TOKEN_INVALID": (401, "The access token is invalid."),
    "TOKEN_EXPIRED": (401, "The access token has expired."),
    "TOKEN_REVOKED": (401, "The refresh token has been revoked."),
    "INVALID_CREDENTIALS": (401, "Email or password is incorrect."),
    "FORBIDDEN_ROLE": (403, "Your role does not permit this action."),
    "NOT_PROJECT_MEMBER": (403, "You are not a member of this project."),
    "NOT_FOUND": (404, "The requested resource was not found."),
    "METHOD_NOT_ALLOWED": (405, "The method is not allowed for this resource."),
    "EMAIL_TAKEN": (409, "An account with this email already exists."),
    "DUPLICATE_PROJECT": (409, "You already own a project with this name."),
    "ALREADY_MEMBER": (409, "The user is already a member of this project."),
    "LAST_OWNER": (409, "A project must retain at least one owner."),
    "PROJECT_ARCHIVED": (409, "The project is archived and cannot accept new documents."),
    "INVALID_STATE": (409, "The requested transition is not allowed from the current state."),
    "UPLOAD_NOT_PENDING": (409, "No upload is awaiting confirmation for this document."),
    "UPLOAD_EXPIRED": (409, "The upload window has closed; request a new ticket."),
    "OBJECT_NOT_STORED": (409, "This document is not stored as an object."),
    "REVISION_CONFLICT": (409, "The resource was modified by another request."),
    "DOCUMENT_DELETED": (410, "The document has been deleted."),
    "BAD_REQUEST": (400, "The request could not be processed."),
    "CONFIRMATION_MISMATCH": (400, "The confirmation value does not match the project name."),
    "FILE_REQUIRED": (400, "A file part named 'file' is required."),
    "INVALID_FILENAME": (400, "The file name is not valid."),
    "NAME_REQUIRED": (400, "A project name is required."),
    "INVALID_FILTER": (400, "A filter or pagination parameter is invalid."),
    "PASSWORD_TOO_WEAK": (400, "The password does not meet the policy."),
    "FILE_TOO_LARGE": (413, "The file exceeds the upload size limit."),
    "UNSUPPORTED_MEDIA_TYPE": (415, "The file type is not supported."),
    "VALIDATION_ERROR": (422, "The request failed validation."),
    "UPLOAD_MISMATCH": (422, "The uploaded object does not match the upload ticket."),
    "EMPTY_FILE": (422, "The uploaded file is empty."),
    "MIME_MISMATCH": (422, "The file content does not match its declared media type."),
    "CHECKSUM_MISMATCH": (422, "The declared checksum does not match the uploaded bytes."),
    "MISSING_REQUIRED_FIELD": (422, "A required metadata field is missing."),
    "OBJECT_MISSING": (422, "The uploaded object could not be found."),
    "USER_NOT_FOUND": (422, "No user exists with that email address."),
    "RATE_LIMITED": (429, "Too many requests; retry later."),
    "INTERNAL_ERROR": (500, "An unexpected error occurred."),
    "DEPENDENCY_UNAVAILABLE": (503, "A required dependency is unavailable."),
    "STORAGE_UNAVAILABLE": (503, "Object storage is not configured or unreachable."),
    "STORAGE_QUOTA_EXCEEDED": (507, "The project storage quota has been exhausted."),
}

_HTTP_EXCEPTION_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "NOT_AUTHENTICATED",
    403: "FORBIDDEN_ROLE",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    407: "NOT_AUTHENTICATED",
    409: "INVALID_STATE",
    410: "DOCUMENT_DELETED",
    413: "FILE_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    503: "DEPENDENCY_UNAVAILABLE",
    507: "STORAGE_QUOTA_EXCEEDED",
}


class AppError(Exception):
    """A planned failure that maps to a code in :data:`ERROR_CODES`."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        field: str | None = None,
        details: dict[str, Any] | None = None,
        errors: list[dict[str, Any]] | None = None,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
        persist_changes: bool = False,
    ) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"Unknown error code: {code}")
        default_status, default_message = ERROR_CODES[code]
        super().__init__(message or default_message)
        self.code = code
        self.message = message or default_message
        self.status_code = status_code or default_status
        self.field = field
        self.details = details
        self.errors = errors
        self.headers = headers or {}
        # Security revocations must survive the failing request that detected them.
        self.persist_changes = persist_changes


def error_payload(
    request: Request,
    code: str,
    message: str,
    *,
    field: str | None = None,
    details: dict[str, Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    request_id = getattr(request.state, "request_id", None) or "req_unknown"
    error: dict[str, Any] = {"code": code, "message": message, "request_id": request_id}
    if field is not None:
        error["field"] = field
    if details is not None:
        error["details"] = details
    if errors:
        error["errors"] = errors
    return {"error": error}


def _json_error(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    field: str | None = None,
    details: dict[str, Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=error_payload(
            request,
            code,
            message,
            field=field,
            details=details,
            errors=errors,
        ),
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach handlers so no endpoint can emit a differently shaped error."""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        headers = dict(exc.headers)
        has_challenge = any(name.lower() == "www-authenticate" for name in headers)
        if exc.status_code == 401 and not has_challenge:
            headers["WWW-Authenticate"] = "Bearer"
        return _json_error(
            request,
            exc.status_code,
            exc.code,
            exc.message,
            field=exc.field,
            details=exc.details,
            errors=exc.errors,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors: list[dict[str, Any]] = []
        for item in exc.errors():
            location = [
                str(part)
                for part in item.get("loc", ())
                if part not in ("body", "query", "path", "header", "cookie")
            ]
            errors.append(
                {
                    "field": ".".join(location) or "request",
                    "message": str(item.get("msg", "Invalid value.")),
                    "type": str(item.get("type", "value_error")),
                }
            )
        return _json_error(
            request,
            422,
            "VALIDATION_ERROR",
            "Request validation failed.",
            errors=errors,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _HTTP_EXCEPTION_CODES.get(
            exc.status_code,
            "INTERNAL_ERROR" if exc.status_code >= 500 else "BAD_REQUEST",
        )
        message = exc.detail if isinstance(exc.detail, str) else ERROR_CODES[code][1]
        return _json_error(
            request,
            exc.status_code,
            code,
            message,
            headers=dict(getattr(exc, "headers", None) or {}),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error while processing %s %s", request.method, request.url.path)
        request_id = getattr(request.state, "request_id", None)
        # This handler runs outside the request-ID middleware, so mirror the header here.
        headers = {REQUEST_ID_HEADER: request_id} if request_id else None
        return _json_error(
            request,
            500,
            "INTERNAL_ERROR",
            ERROR_CODES["INTERNAL_ERROR"][1],
            headers=headers,
        )
