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
    size_bytes: int
    checksum: str = Field(examples=["sha256:9f2c..."])
    status: DocumentStatus
    revision: int
    uploaded_by: str
    created_at: datetime
    updated_at: datetime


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
