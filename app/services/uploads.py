"""Presigned direct uploads.

Two-step ingest keeps large bytes off the API process:

1. ``create_upload_ticket`` reserves a document row and signs one POST policy for one key, media
   type and exact byte length (enforced by the storage server, not just by the API).
2. ``confirm_upload`` proves the object exists, re-checks size, media type and magic bytes, then
   moves the document into the normal ``uploaded -> validating -> queued`` pipeline.

The bucket is private for the whole lifetime of an object: clients only ever hold short-lived,
single-key presigned URLs.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import Document, Project
from app.repositories import documents as document_repo
from app.services import documents as document_service
from app.services.validation import (
    compatible_mime,
    normalize_mime,
    sanitize_filename,
    sniff_mime,
)
from app.storage.s3 import PresignedUrl, S3Storage


@dataclass(frozen=True, slots=True)
class UploadTicket:
    document: Document
    url: str
    fields: dict[str, str]
    expires_at: datetime


def _validation_checks(
    *, filename: str, size_bytes: int, declared: str, detected: str | None, checksum: str
) -> list[dict[str, Any]]:
    return [
        {
            "rule": "file.present",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"filename": filename},
        },
        {
            "rule": "file.size",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"bytes": size_bytes},
        },
        {
            "rule": "file.mime_type",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"declared": declared, "detected": detected},
        },
        {
            "rule": "file.checksum",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"algorithm": "sha256", "value": checksum, "client_supplied": False},
        },
    ]


def create_upload_ticket(
    session: Session,
    *,
    user_id: UUID,
    project: Project,
    filename: str,
    mime_type: str,
    size_bytes: int,
    storage: S3Storage,
    settings: Settings,
) -> UploadTicket:
    if project.is_archived:
        raise AppError(
            "PROJECT_ARCHIVED",
            "This project is archived and cannot accept documents.",
        )

    safe_name = sanitize_filename(filename)
    declared = normalize_mime(mime_type)
    if declared not in set(settings.allowed_mime_types):
        raise AppError(
            "UNSUPPORTED_MEDIA_TYPE",
            "The file type is not supported.",
            field="mime_type",
            details={"declared": declared or None, "allowed": sorted(settings.allowed_mime_types)},
        )

    if size_bytes <= 0:
        raise AppError("EMPTY_FILE", "The uploaded file is empty.", field="size_bytes")
    if size_bytes > settings.max_upload_bytes:
        raise AppError(
            "FILE_TOO_LARGE",
            f"File exceeds the {settings.max_upload_bytes // (1024 * 1024) or 1} MB limit.",
            field="size_bytes",
            details={"limit_bytes": settings.max_upload_bytes, "received_bytes": size_bytes},
        )

    used_bytes = document_repo.sum_size_for_project(session, project.id)
    if used_bytes + size_bytes > settings.s3_max_project_bytes:
        raise AppError(
            "STORAGE_QUOTA_EXCEEDED",
            "This project has reached its storage quota.",
            details={
                "scope": "project",
                "limit_bytes": settings.s3_max_project_bytes,
                "used_bytes": used_bytes,
                "requested_bytes": size_bytes,
            },
        )

    used_by_user = document_repo.sum_size_for_user(session, user_id)
    if used_by_user + size_bytes > settings.s3_max_user_bytes:
        raise AppError(
            "STORAGE_QUOTA_EXCEEDED",
            "Your account has reached its storage quota.",
            details={
                "scope": "user",
                "limit_bytes": settings.s3_max_user_bytes,
                "used_bytes": used_by_user,
                "requested_bytes": size_bytes,
            },
        )

    key = f"projects/{project.id}/documents/{uuid.uuid4().hex}/{safe_name}"
    expires_at = utcnow() + timedelta(seconds=settings.s3_upload_url_ttl_seconds)
    document = document_repo.create_pending(
        session,
        project_id=project.id,
        uploaded_by=user_id,
        filename=safe_name,
        mime_type=declared,
        size_bytes=size_bytes,
        storage_key=key,
        storage_bucket=storage.bucket,
        upload_expires_at=expires_at,
    )
    presigned = storage.presign_post(
        key=key, content_type=declared, content_length=size_bytes
    )
    return UploadTicket(
        document=document,
        url=presigned.url,
        fields=presigned.fields,
        expires_at=presigned.expires_at,
    )


def confirm_upload(
    session: Session,
    *,
    user_id: UUID,
    document: Document,
    storage: S3Storage,
    settings: Settings,
) -> Document:
    if document.storage_key is None or document.status != "uploaded":
        raise AppError(
            "UPLOAD_NOT_PENDING",
            "This document has no upload awaiting confirmation.",
            details={"status": document.status},
        )

    if document.upload_expires_at is not None:
        expires_at = document_service.ensure_aware(document.upload_expires_at)
        if expires_at <= utcnow():
            raise AppError(
                "UPLOAD_EXPIRED",
                "The upload window has closed; request a new upload ticket.",
                details={"expired_at": expires_at.isoformat()},
            )

    stored = storage.head(document.storage_key)
    if stored is None:
        raise AppError(
            "OBJECT_MISSING",
            "No object was uploaded for this ticket.",
        )

    def reject_and_delete(code: str, message: str, **details: Any) -> AppError:
        # A rejected object must not keep costing storage.
        storage.delete(document.storage_key or "")
        return AppError(code, message, details=details or None)

    if stored.size_bytes <= 0:
        raise reject_and_delete("EMPTY_FILE", "The uploaded object is empty.")
    if stored.size_bytes > settings.max_upload_bytes:
        raise reject_and_delete(
            "FILE_TOO_LARGE",
            f"File exceeds the {settings.max_upload_bytes // (1024 * 1024) or 1} MB limit.",
            limit_bytes=settings.max_upload_bytes,
            received_bytes=stored.size_bytes,
        )
    if document.size_bytes is not None and stored.size_bytes != document.size_bytes:
        raise reject_and_delete(
            "UPLOAD_MISMATCH",
            "The uploaded object does not match the length declared in the ticket.",
            declared_bytes=document.size_bytes,
            received_bytes=stored.size_bytes,
        )

    stored_type = normalize_mime(stored.content_type)
    if stored_type and stored_type != document.mime_type:
        raise reject_and_delete(
            "UPLOAD_MISMATCH",
            "The uploaded object does not match the media type declared in the ticket.",
            declared=document.mime_type,
            received=stored_type,
        )

    payload = storage.read(document.storage_key, limit=settings.max_upload_bytes)
    detected = sniff_mime(payload)
    if not compatible_mime(document.mime_type, detected):
        raise reject_and_delete(
            "MIME_MISMATCH",
            f"File content does not match the declared type '{document.mime_type}'.",
            declared=document.mime_type,
            detected=detected,
        )

    checksum = f"sha256:{hashlib.sha256(payload).hexdigest()}"
    document.size_bytes = len(payload)
    document.checksum = checksum
    document.etag = stored.etag
    document.upload_expires_at = None
    document.updated_at = utcnow()

    document_repo.add_validation_results(
        session,
        document.id,
        _validation_checks(
            filename=document.filename,
            size_bytes=document.size_bytes,
            declared=document.mime_type,
            detected=detected,
            checksum=checksum,
        ),
    )
    record = document.metadata_record
    if record is not None:
        record.data = {
            "filename": document.filename,
            "mime_type": document.mime_type,
            "size_bytes": document.size_bytes,
            "checksum": checksum,
            "etag": stored.etag,
            "storage_bucket": document.storage_bucket,
            "ingest": "direct_upload",
            "page_count": None,
        }
        record.status = "pending"
        record.updated_at = document.updated_at

    document_service.transition_document(
        session,
        document,
        "validating",
        actor_id=user_id,
        reason="upload_received",
    )
    document_service.transition_document(
        session,
        document,
        "queued",
        actor_id=user_id,
        reason="upload_validated",
    )
    return document


@dataclass(frozen=True, slots=True)
class PurgeResult:
    scanned: int
    purged: int
    failed: int

    def as_dict(self) -> dict[str, int]:
        return {"scanned": self.scanned, "purged": self.purged, "failed": self.failed}


def purge_expired_uploads(
    session: Session,
    *,
    storage: S3Storage,
    now: datetime | None = None,
    batch_size: int = 500,
) -> PurgeResult:
    """Delete objects whose upload was never confirmed, and archive their rows.

    The object is deleted first: if storage is unavailable the row stays pending and the next
    sweep retries, rather than losing the only pointer to an object that still costs money.
    """

    cutoff = now or utcnow()
    documents = document_repo.list_expired_pending(session, cutoff, limit=batch_size)

    purged = 0
    failed = 0
    for document in documents:
        try:
            if document.storage_key is not None:
                storage.delete(document.storage_key)
            document_service.expire_pending_upload(session, document)
            purged += 1
        except AppError:
            failed += 1

    return PurgeResult(scanned=len(documents), purged=purged, failed=failed)


def presign_download(
    document: Document, storage: S3Storage
) -> PresignedUrl:
    if document.storage_key is None:
        raise AppError(
            "OBJECT_NOT_STORED",
            "This document is stored in the database; use the content endpoint.",
        )
    return storage.presign_get(
        key=document.storage_key,
        content_disposition=document_service.content_disposition(document.filename),
        content_type=document.mime_type,
    )
