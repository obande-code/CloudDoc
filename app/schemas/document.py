"""Request and response schemas for documents, status and audit history."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.state import DocumentStatus

DocumentOrdering = Literal[
    "created_at",
    "-created_at",
    "size_bytes",
    "-size_bytes",
    "filename",
    "-filename",
]


class DocumentOut(BaseModel):
    id: str
    project_id: str
    filename: str
    mime_type: str
    size_bytes: int | None = Field(
        default=None, description="Null while a direct upload is still pending confirmation."
    )
    checksum: str | None = Field(default=None, examples=["sha256:9f2c..."])
    status: DocumentStatus
    revision: int
    uploaded_by: str
    upload_expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class UploadTicketRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "filename": "invoice-2026-04.pdf",
                    "mime_type": "application/pdf",
                    "size_bytes": 48213,
                }
            ]
        }
    )

    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(
        min_length=1,
        max_length=255,
        description="Media type the client will send; it is signed into the URL.",
    )
    size_bytes: int = Field(
        gt=0,
        description="Exact byte length; it is signed into the URL and enforced on confirm.",
    )


class UploadTicketOut(BaseModel):
    document: DocumentOut
    upload_url: str = Field(description="Short-lived endpoint for the multipart POST.")
    method: Literal["POST"] = "POST"
    fields: dict[str, str] = Field(
        description=(
            "Form fields to send before the file part. The policy fixes the key, the media type "
            "and the exact byte range."
        )
    )
    expires_at: datetime


class DownloadUrlOut(BaseModel):
    url: str = Field(description="Short-lived, single-object GET URL.")
    method: Literal["GET"] = "GET"
    expires_at: datetime
    filename: str
    mime_type: str
    size_bytes: int | None = None
    checksum: str | None = None


class DocumentStatusOut(BaseModel):
    status: DocumentStatus
    revision: int
    updated_at: datetime


class DocumentHistoryEvent(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_status: DocumentStatus | None = Field(default=None, alias="from")
    to_status: DocumentStatus = Field(alias="to")
    actor: str | None = Field(
        default=None, description="User ID, or null when the transition was performed by a system."
    )
    reason: str
    revision: int
    created_at: datetime


class HistoryPage(BaseModel):
    next: str | None = None
    results: list[DocumentHistoryEvent]


class ValidationResultOut(BaseModel):
    rule: str
    outcome: Literal["pass", "fail", "error"]
    reason_code: str | None = None
    observed: dict[str, Any] | None = None
    created_at: datetime


class DocumentValidationOut(BaseModel):
    document_id: str
    status: DocumentStatus
    results: list[ValidationResultOut]


class DocumentMetadataOut(BaseModel):
    document_id: str
    revision: int
    status: Literal["pending", "complete", "failed"]
    extractor_version: str
    data: dict[str, Any]
    updated_at: datetime
