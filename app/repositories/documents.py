"""Document, metadata, validation and audit data access."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models import Document, DocumentMetadata, StatusEvent, ValidationResult

_ORDERING = {
    "created_at": Document.created_at,
    "size_bytes": Document.size_bytes,
    "filename": func.lower(Document.filename),
}


def get(
    session: Session,
    document_id: uuid.UUID,
    *,
    include_deleted: bool = False,
    for_update: bool = False,
) -> Document | None:
    statement = select(Document).where(Document.id == document_id)
    if not include_deleted:
        statement = statement.where(Document.deleted_at.is_(None))
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def create(
    session: Session,
    *,
    project_id: uuid.UUID,
    uploaded_by: uuid.UUID,
    filename: str,
    mime_type: str,
    size_bytes: int,
    checksum: str,
    content: bytes,
    metadata: dict[str, Any],
    validation_checks: Sequence[dict[str, Any]],
) -> Document:
    """Insert a queued document with its metadata, validation rows and first audit event."""

    now = utcnow()
    document = Document(
        project_id=project_id,
        uploaded_by=uploaded_by,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
        checksum=checksum,
        content=content,
        status="queued",
        revision=1,
        created_at=now,
        updated_at=now,
    )
    session.add(document)
    session.flush()

    session.add(
        DocumentMetadata(
            document_id=document.id,
            revision=1,
            status="pending",
            extractor_version="ingest-1",
            data=metadata,
            updated_at=now,
        )
    )
    for check in validation_checks:
        session.add(
            ValidationResult(
                document_id=document.id,
                rule=check["rule"],
                outcome=check["outcome"],
                reason_code=check.get("reason_code"),
                observed=check.get("observed"),
                created_at=now,
            )
        )
    session.add(
        StatusEvent(
            document_id=document.id,
            from_status=None,
            to_status="queued",
            actor_id=uploaded_by,
            reason_code="upload_accepted",
            revision=1,
            created_at=now,
        )
    )
    session.flush()
    return document


def create_pending(
    session: Session,
    *,
    project_id: uuid.UUID,
    uploaded_by: uuid.UUID,
    filename: str,
    mime_type: str,
    size_bytes: int,
    storage_key: str,
    storage_bucket: str,
    upload_expires_at: datetime,
) -> Document:
    """Reserve a document for a presigned upload; bytes and digest arrive at confirmation."""

    now = utcnow()
    document = Document(
        project_id=project_id,
        uploaded_by=uploaded_by,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
        checksum=None,
        content=None,
        storage_key=storage_key,
        storage_bucket=storage_bucket,
        upload_expires_at=upload_expires_at,
        status="uploaded",
        revision=1,
        created_at=now,
        updated_at=now,
    )
    session.add(document)
    session.flush()

    session.add(
        DocumentMetadata(
            document_id=document.id,
            revision=1,
            status="pending",
            extractor_version="ingest-1",
            data={
                "filename": filename,
                "mime_type": mime_type,
                "size_bytes": size_bytes,
                "checksum": None,
                "ingest": "direct_upload",
                "page_count": None,
            },
            updated_at=now,
        )
    )
    session.add(
        StatusEvent(
            document_id=document.id,
            from_status=None,
            to_status="uploaded",
            actor_id=uploaded_by,
            reason_code="upload_ticket_issued",
            revision=1,
            created_at=now,
        )
    )
    session.flush()
    return document


def list_expired_pending(
    session: Session, cutoff: datetime, *, limit: int = 500
) -> list[Document]:
    """Unconfirmed uploads whose ticket window closed, locked for the cleanup worker."""

    return list(
        session.scalars(
            select(Document)
            .where(
                Document.status == "uploaded",
                Document.upload_expires_at.is_not(None),
                Document.upload_expires_at <= cutoff,
                Document.deleted_at.is_(None),
            )
            .order_by(Document.upload_expires_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )


def add_validation_results(
    session: Session, document_id: uuid.UUID, checks: Sequence[dict[str, Any]]
) -> None:
    now = utcnow()
    for check in checks:
        session.add(
            ValidationResult(
                document_id=document_id,
                rule=check["rule"],
                outcome=check["outcome"],
                reason_code=check.get("reason_code"),
                observed=check.get("observed"),
                created_at=now,
            )
        )
    session.flush()


def sum_size_for_project(session: Session, project_id: uuid.UUID) -> int:
    """Stored bytes for quota enforcement; pending uploads count at their declared size."""

    total = session.scalar(
        select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
            Document.project_id == project_id,
            Document.deleted_at.is_(None),
        )
    )
    return int(total or 0)


def sum_size_for_user(session: Session, user_id: uuid.UUID) -> int:
    """Stored bytes across every active project this user has uploaded into."""

    total = session.scalar(
        select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
            Document.uploaded_by == user_id,
            Document.deleted_at.is_(None),
        )
    )
    return int(total or 0)


def list_for_project(
    session: Session,
    project_id: uuid.UUID,
    *,
    statuses: Sequence[str] | None = None,
    mime_types: Sequence[str] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    query: str | None = None,
    ordering: str = "-created_at",
) -> list[Document]:
    statement = select(Document).where(
        Document.project_id == project_id,
        Document.deleted_at.is_(None),
    )
    if statuses:
        statement = statement.where(Document.status.in_(statuses))
    if mime_types:
        statement = statement.where(
            func.lower(Document.mime_type).in_([mime.lower() for mime in mime_types])
        )
    if created_after is not None:
        statement = statement.where(Document.created_at >= created_after)
    if created_before is not None:
        statement = statement.where(Document.created_at < created_before)
    if query:
        statement = statement.where(Document.filename.icontains(query, autoescape=True))

    field = ordering.lstrip("-")
    column = _ORDERING.get(field)
    if column is None:
        raise ValueError(f"Unsupported ordering: {ordering}")
    direction = column.desc() if ordering.startswith("-") else column.asc()
    statement = statement.order_by(direction, Document.id.asc())
    return list(session.scalars(statement))


def list_active_for_project(session: Session, project_id: uuid.UUID) -> list[Document]:
    return list(
        session.scalars(
            select(Document).where(
                Document.project_id == project_id,
                Document.deleted_at.is_(None),
            )
        )
    )


def add_status_event(
    session: Session,
    document: Document,
    *,
    from_status: str | None,
    to_status: str,
    actor_id: uuid.UUID | None,
    reason: str,
    revision: int,
    created_at: datetime,
) -> StatusEvent:
    event = StatusEvent(
        document_id=document.id,
        from_status=from_status,
        to_status=to_status,
        actor_id=actor_id,
        reason_code=reason,
        revision=revision,
        created_at=created_at,
    )
    session.add(event)
    return event


def list_events(session: Session, document_id: uuid.UUID) -> list[StatusEvent]:
    return list(
        session.scalars(
            select(StatusEvent)
            .where(StatusEvent.document_id == document_id)
            .order_by(StatusEvent.id)
        )
    )


def touch_metadata(session: Session, document: Document, *, status: str) -> None:
    record = document.metadata_record
    if record is None:
        record = DocumentMetadata(
            document_id=document.id,
            revision=document.revision,
            status=status,
            extractor_version="ingest-1",
            data={},
            updated_at=utcnow(),
        )
        session.add(record)
        return
    record.status = status
    record.updated_at = utcnow()
