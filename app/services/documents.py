"""Document operations, status transitions and audit history."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import quote
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import AppError
from app.db.models import Document, DocumentMetadata, StatusEvent
from app.domain.state import REPROCESSABLE_STATES, ensure_transition
from app.repositories import documents as document_repo
from app.schemas.document import (
    DocumentHistoryEvent,
    DocumentMetadataOut,
    DocumentOut,
    DocumentStatusOut,
    DocumentValidationOut,
    ValidationResultOut,
)
from app.services.validation import ValidatedUpload

_ORDERING_FIELDS = {"created_at", "size_bytes", "filename"}


def ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def create_document(
    *,
    session: Session,
    user_id: UUID,
    project_id: UUID,
    upload: ValidatedUpload,
) -> Document:
    """Persist a validated upload as ``queued`` and open its audit trail."""

    return document_repo.create(
        session,
        project_id=project_id,
        uploaded_by=user_id,
        filename=upload.filename,
        mime_type=upload.mime_type,
        size_bytes=upload.size_bytes,
        checksum=upload.checksum,
        content=upload.content,
        metadata={
            "filename": upload.filename,
            "mime_type": upload.mime_type,
            "size_bytes": upload.size_bytes,
            "checksum": upload.checksum,
            "page_count": None,
        },
        validation_checks=upload.checks,
    )


def document_to_out(document: Document) -> DocumentOut:
    return DocumentOut(
        id=str(document.id),
        project_id=str(document.project_id),
        filename=document.filename,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        checksum=document.checksum,
        status=document.status,
        revision=document.revision,
        uploaded_by=str(document.uploaded_by),
        upload_expires_at=document.upload_expires_at,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


def status_to_out(document: Document) -> DocumentStatusOut:
    return DocumentStatusOut(
        status=document.status,
        revision=document.revision,
        updated_at=document.updated_at,
    )


def event_to_out(event: StatusEvent) -> DocumentHistoryEvent:
    return DocumentHistoryEvent(
        from_status=event.from_status,
        to_status=event.to_status,
        actor=str(event.actor_id) if event.actor_id else None,
        reason=event.reason_code,
        revision=event.revision,
        created_at=event.created_at,
    )


def metadata_to_out(document: Document) -> DocumentMetadataOut:
    record: DocumentMetadata | None = document.metadata_record
    if record is None:
        return DocumentMetadataOut(
            document_id=str(document.id),
            revision=document.revision,
            status="pending",
            extractor_version="ingest-1",
            data={},
            updated_at=document.updated_at,
        )
    return DocumentMetadataOut(
        document_id=str(document.id),
        revision=record.revision,
        status=record.status,
        extractor_version=record.extractor_version,
        data=record.data,
        updated_at=record.updated_at,
    )


def validation_to_out(document: Document) -> DocumentValidationOut:
    results = [
        ValidationResultOut(
            rule=item.rule,
            outcome=item.outcome,
            reason_code=item.reason_code,
            observed=item.observed,
            created_at=item.created_at,
        )
        for item in document.validation_results
    ]
    return DocumentValidationOut(
        document_id=str(document.id),
        status=document.status,
        results=results,
    )


def list_documents(
    session: Session,
    project_id: UUID,
    *,
    statuses: Sequence[str] | None = None,
    mime_types: Sequence[str] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    query: str | None = None,
    ordering: str = "-created_at",
) -> list[Document]:
    if ordering.lstrip("-") not in _ORDERING_FIELDS:
        raise AppError("INVALID_FILTER", f"'{ordering}' is not a supported ordering.")

    return document_repo.list_for_project(
        session,
        project_id,
        statuses=statuses,
        mime_types=mime_types,
        created_after=ensure_aware(created_after) if created_after else None,
        created_before=ensure_aware(created_before) if created_before else None,
        query=query,
        ordering=ordering,
    )


def list_events(session: Session, document_id: UUID) -> list[StatusEvent]:
    return document_repo.list_events(session, document_id)


def transition_document(
    session: Session,
    document: Document,
    target: str,
    *,
    actor_id: UUID | None,
    reason: str,
    enforce: bool = True,
) -> None:
    """Change status and append the immutable audit event in the same transaction."""

    if enforce:
        ensure_transition(document.status, target)

    previous = document.status
    document.status = target
    document.revision += 1
    document.updated_at = utcnow()
    document_repo.add_status_event(
        session,
        document,
        from_status=previous,
        to_status=target,
        actor_id=actor_id,
        reason=reason,
        revision=document.revision,
        created_at=document.updated_at,
    )
    session.flush()


def reprocess_document(session: Session, user_id: UUID, document: Document) -> DocumentStatusOut:
    if document.status not in REPROCESSABLE_STATES:
        raise AppError(
            "INVALID_STATE",
            "Only failed or invalid documents can be reprocessed "
            f"(current status: {document.status}).",
            details={"status": document.status},
        )
    transition_document(
        session,
        document,
        "queued",
        actor_id=user_id,
        reason="reprocess_requested",
    )
    return status_to_out(document)


def request_extraction(session: Session, user_id: UUID, document: Document) -> DocumentStatusOut:
    if document.status == "archived":
        raise AppError("INVALID_STATE", "Archived documents cannot be re-extracted.")
    document_repo.touch_metadata(session, document, status="pending")
    document.updated_at = utcnow()
    session.flush()
    return status_to_out(document)


def soft_delete_document(session: Session, user_id: UUID, document: Document) -> None:
    transition_document(
        session,
        document,
        "archived",
        actor_id=user_id,
        reason="document_deleted",
        enforce=False,
    )
    document.deleted_at = utcnow()
    session.flush()


def expire_pending_upload(session: Session, document: Document) -> None:
    """Archive an unconfirmed upload after its ticket window closed.

    The row is kept for the audit trail but hidden from reads and listings.
    """

    transition_document(
        session,
        document,
        "archived",
        actor_id=None,
        reason="upload_expired",
        enforce=False,
    )
    document.deleted_at = utcnow()
    session.flush()


def content_disposition(filename: str) -> str:
    fallback = filename.encode("ascii", "ignore").decode("ascii").replace('"', "") or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"
