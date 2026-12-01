"""Document endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from app.api.deps import (
    CurrentUser,
    PageParamsDep,
    SessionDep,
    SettingsDep,
    StorageDep,
    require_storage,
)
from app.core.errors import AppError
from app.core.pagination import paginate
from app.domain.state import DocumentStatus
from app.repositories import idempotency as idempotency_repo
from app.schemas.common import COMMON_ERROR_RESPONSES, ErrorEnvelope, Page
from app.schemas.document import (
    DocumentMetadataOut,
    DocumentOrdering,
    DocumentOut,
    DocumentStatusOut,
    DocumentValidationOut,
    DownloadUrlOut,
    HistoryPage,
    UploadTicketOut,
    UploadTicketRequest,
)
from app.services import documents as document_service
from app.services import uploads as upload_service
from app.services.access import document_for_user, project_for_user
from app.services.validation import validate_upload

router = APIRouter(
    prefix="/projects/{project_id}/documents",
    tags=["Documents"],
    responses=COMMON_ERROR_RESPONSES,
)
documents_router = APIRouter(
    prefix="/documents",
    tags=["Documents"],
    responses=COMMON_ERROR_RESPONSES,
)


@router.get(
    "",
    response_model=Page[DocumentOut],
    summary="List documents in a project",
    description=(
        "Newest first by default. `status` and `mime_type` are repeatable; `created_after` is "
        "inclusive and `created_before` is exclusive; `q` matches the filename, case-insensitively."
    ),
)
def list_documents(
    project_id: str,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    params: PageParamsDep,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    mime_type: Annotated[list[str] | None, Query()] = None,
    created_after: Annotated[datetime | None, Query()] = None,
    created_before: Annotated[datetime | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    ordering: Annotated[DocumentOrdering, Query()] = "-created_at",
) -> Any:
    project, _ = project_for_user(session, user, project_id)
    documents = document_service.list_documents(
        session,
        project.id,
        statuses=status,
        mime_types=mime_type,
        created_after=created_after,
        created_before=created_before,
        query=q,
        ordering=ordering,
    )
    results = [document_service.document_to_out(document) for document in documents]
    settings = request.app.state.settings
    return paginate(results, params=params, request=request, settings=settings)


@router.post(
    "",
    status_code=201,
    response_model=DocumentOut,
    summary="Upload a document",
    description=(
        "Multipart upload (`file` part). The bytes are checked for size, media type, magic-byte "
        "agreement and optional SHA-256 before the document is accepted as `queued`.\n\n"
        "Send `Idempotency-Key` to make retries safe: replaying the same key returns the original "
        "response with `Idempotent-Replay: true`."
    ),
    responses={
        201: {"description": "Document accepted and queued for processing"},
        409: {"model": ErrorEnvelope, "description": "Project archived"},
        413: {"model": ErrorEnvelope, "description": "File exceeds the size limit"},
        415: {"model": ErrorEnvelope, "description": "Unsupported media type"},
        422: {
            "model": ErrorEnvelope,
            "description": "Empty file, MIME mismatch or checksum mismatch",
        },
    },
)
async def upload_document(
    project_id: str,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    file: Annotated[UploadFile | None, File(description="The document bytes.")] = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=200)
    ] = None,
    x_content_sha256: Annotated[str | None, Header(alias="X-Content-SHA256")] = None,
) -> Any:
    project, _ = project_for_user(session, user, project_id, minimum="editor")

    if project.is_archived:
        raise AppError(
            "PROJECT_ARCHIVED",
            "This project is archived and cannot accept documents.",
        )

    cache_key = f"{user.id}:{project.id}:{idempotency_key}" if idempotency_key else None
    if cache_key is not None:
        cached = idempotency_repo.get(session, cache_key)
        if cached is not None:
            return JSONResponse(
                content=cached.response_body,
                status_code=cached.response_status,
                headers={"Idempotent-Replay": "true"},
            )

    if file is None:
        raise AppError("FILE_REQUIRED", "Send the document in a multipart 'file' field.")

    content = await file.read(settings.max_upload_bytes + 1)
    upload = validate_upload(
        raw_filename=file.filename,
        declared_mime=file.content_type,
        content=content,
        client_checksum=x_content_sha256,
        max_bytes=settings.max_upload_bytes,
        allowed_mime_types=settings.allowed_mime_types,
    )

    document = document_service.create_document(
        session=session,
        user_id=user.id,
        project_id=project.id,
        upload=upload,
    )
    result = document_service.document_to_out(document)
    if cache_key is not None:
        idempotency_repo.put(
            session,
            key=cache_key,
            user_id=user.id,
            project_id=project.id,
            response_status=201,
            response_body=result.model_dump(mode="json"),
        )
    return result


@router.post(
    "/uploads",
    status_code=201,
    response_model=UploadTicketOut,
    summary="Request a direct-upload URL",
    description=(
        "Reserves a document and returns a short-lived presigned `POST` policy. The policy fixes "
        "the key, the media type and an exact `content-length-range`, so the storage server "
        "rejects a larger or smaller file before storing it. Send a multipart form with every "
        "field from `fields`, then the file part, then call "
        "`POST /documents/{document_id}/upload/complete`.\n\n"
        "The project must not be archived, the media type must be allowed, the declared length "
        "must fit `CLOUDDOC_MAX_UPLOAD_BYTES`, and the project must stay under "
        "`CLOUDDOC_S3_MAX_PROJECT_BYTES`."
    ),
    responses={
        409: {"model": ErrorEnvelope, "description": "Project archived"},
        413: {"model": ErrorEnvelope, "description": "Declared size exceeds the upload limit"},
        415: {"model": ErrorEnvelope, "description": "Unsupported media type"},
        503: {"model": ErrorEnvelope, "description": "Object storage is not configured"},
        507: {"model": ErrorEnvelope, "description": "Project storage quota exhausted"},
    },
)
def create_upload_ticket(
    project_id: str,
    payload: UploadTicketRequest,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
) -> UploadTicketOut:
    project, _ = project_for_user(session, user, project_id, minimum="editor")
    ticket = upload_service.create_upload_ticket(
        session,
        user_id=user.id,
        project=project,
        filename=payload.filename,
        mime_type=payload.mime_type,
        size_bytes=payload.size_bytes,
        storage=require_storage(storage),
        settings=settings,
    )
    return UploadTicketOut(
        document=document_service.document_to_out(ticket.document),
        upload_url=ticket.url,
        fields=ticket.fields,
        expires_at=ticket.expires_at,
    )


@documents_router.post(
    "/{document_id}/upload/complete",
    response_model=DocumentOut,
    summary="Confirm a direct upload",
    description=(
        "Verifies the stored object (existence, exact length, media type and magic bytes), "
        "records its SHA-256 and ETag, and moves the document to `queued`. A rejected object is "
        "deleted from the bucket so it cannot keep accruing cost."
    ),
    responses={
        409: {"model": ErrorEnvelope, "description": "No pending upload, or the window expired"},
        422: {
            "model": ErrorEnvelope,
            "description": "Object missing, empty, or content/media type mismatch",
        },
        503: {"model": ErrorEnvelope, "description": "Object storage is unavailable"},
    },
)
def confirm_upload(
    document_id: str,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
) -> DocumentOut:
    document, _, _ = document_for_user(session, user, document_id, minimum="editor")
    confirmed = upload_service.confirm_upload(
        session,
        user_id=user.id,
        document=document,
        storage=require_storage(storage),
        settings=settings,
    )
    return document_service.document_to_out(confirmed)


@documents_router.get(
    "/{document_id}/download-url",
    response_model=DownloadUrlOut,
    summary="Get a secure download URL",
    description=(
        "Returns a short-lived presigned `GET` for the stored object. The bucket stays private; "
        "the URL is the only way to read the bytes."
    ),
    responses={
        409: {"model": ErrorEnvelope, "description": "Document is not stored as an object"},
        503: {"model": ErrorEnvelope, "description": "Object storage is unavailable"},
    },
)
def get_download_url(
    document_id: str,
    user: CurrentUser,
    session: SessionDep,
    storage: StorageDep,
) -> DownloadUrlOut:
    document, _, _ = document_for_user(session, user, document_id)
    presigned = upload_service.presign_download(document, require_storage(storage))
    return DownloadUrlOut(
        url=presigned.url,
        expires_at=presigned.expires_at,
        filename=document.filename,
        mime_type=document.mime_type,
        size_bytes=document.size_bytes,
        checksum=document.checksum,
    )


@documents_router.get(
    "/{document_id}",
    response_model=DocumentOut,
    summary="Read a document",
)
def get_document(document_id: str, user: CurrentUser, session: SessionDep) -> DocumentOut:
    document, _, _ = document_for_user(session, user, document_id)
    return document_service.document_to_out(document)


@documents_router.get(
    "/{document_id}/status",
    response_model=DocumentStatusOut,
    summary="Poll document status",
    description="Cheap status read: current state, monotonic revision and last update time.",
)
def get_document_status(
    document_id: str, user: CurrentUser, session: SessionDep
) -> DocumentStatusOut:
    document, _, _ = document_for_user(session, user, document_id)
    return document_service.status_to_out(document)


@documents_router.get(
    "/{document_id}/content",
    summary="Download the original file",
    description=(
        "Streams bytes kept in PostgreSQL. Object-backed documents return `409 "
        "OBJECT_NOT_STORED`: redirecting an authenticated request to storage would forward the "
        "`Authorization` header, which S3 rejects, so use `/documents/{id}/download-url`."
    ),
    response_class=Response,
    responses={
        409: {
            "model": ErrorEnvelope,
            "description": "Document is stored as an object; use the download-url endpoint",
        },
        200: {
            "description": "The stored bytes",
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
def download_content(document_id: str, user: CurrentUser, session: SessionDep) -> Response:
    document, _, _ = document_for_user(session, user, document_id)
    if document.storage_key is not None:
        raise AppError(
            "OBJECT_NOT_STORED",
            "This document is stored as an object; request a presigned URL from "
            f"/api/v1/documents/{document.id}/download-url.",
        )

    content = document.content or b""
    return Response(
        content=content,
        media_type=document.mime_type,
        headers={
            "Content-Disposition": document_service.content_disposition(document.filename),
            "Content-Length": str(document.size_bytes or len(content)),
            "ETag": f'"{document.checksum}"',
            "Accept-Ranges": "bytes",
        },
    )


@documents_router.get(
    "/{document_id}/metadata",
    response_model=DocumentMetadataOut,
    summary="Read extracted metadata",
    description="Basic ingest metadata now; format-specific extraction populates `data` later.",
)
def get_document_metadata(
    document_id: str, user: CurrentUser, session: SessionDep
) -> DocumentMetadataOut:
    document, _, _ = document_for_user(session, user, document_id)
    return document_service.metadata_to_out(document)


@documents_router.get(
    "/{document_id}/validation",
    response_model=DocumentValidationOut,
    summary="Read validation results",
)
def get_document_validation(
    document_id: str, user: CurrentUser, session: SessionDep
) -> DocumentValidationOut:
    document, _, _ = document_for_user(session, user, document_id)
    return document_service.validation_to_out(document)


@documents_router.get(
    "/{document_id}/history",
    response_model=HistoryPage,
    summary="Read status history",
    description="Append-only transition events, oldest first. Page with `cursor`.",
)
def get_document_history(
    document_id: str,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    cursor: Annotated[int, Query(ge=0, description="Index of the first event to return.")] = 0,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> HistoryPage:
    document, _, _ = document_for_user(session, user, document_id)
    events = document_service.list_events(session, document.id)

    window = events[cursor : cursor + page_size]
    next_cursor = cursor + page_size if cursor + page_size < len(events) else None
    next_url = (
        str(request.url.include_query_params(cursor=next_cursor, page_size=page_size))
        if next_cursor is not None
        else None
    )
    return HistoryPage(
        next=next_url,
        results=[document_service.event_to_out(event) for event in window],
    )


@documents_router.post(
    "/{document_id}/reprocess",
    status_code=202,
    response_model=DocumentStatusOut,
    summary="Reprocess a document",
    description="Allowed only for `failed` or `invalid` documents; resets status to `queued`.",
    responses={409: {"model": ErrorEnvelope, "description": "Document is not reprocessable"}},
)
def reprocess_document(
    document_id: str, user: CurrentUser, session: SessionDep
) -> DocumentStatusOut:
    document, _, _ = document_for_user(session, user, document_id, minimum="editor")
    return document_service.reprocess_document(session, user.id, document)


@documents_router.post(
    "/{document_id}/extract",
    status_code=202,
    response_model=DocumentStatusOut,
    summary="Re-run metadata extraction",
    responses={409: {"model": ErrorEnvelope, "description": "Document is archived"}},
)
def extract_document(
    document_id: str, user: CurrentUser, session: SessionDep
) -> DocumentStatusOut:
    document, _, _ = document_for_user(session, user, document_id, minimum="editor")
    return document_service.request_extraction(session, user.id, document)


@documents_router.delete(
    "/{document_id}",
    status_code=204,
    response_class=Response,
    summary="Soft-delete a document",
    description=(
        "Requires the project `owner` role. The row and audit trail are retained; the document "
        "becomes `archived` and disappears from reads and listings. Any stored object is deleted "
        "from the bucket."
    ),
    responses={
        204: {"description": "Document soft-deleted"},
        503: {"model": ErrorEnvelope, "description": "Object storage is unavailable"},
    },
)
def delete_document(
    document_id: str,
    user: CurrentUser,
    session: SessionDep,
    storage: StorageDep,
) -> Response:
    document, _, _ = document_for_user(session, user, document_id, minimum="owner")
    document_service.soft_delete_document(session, user.id, document)
    if document.storage_key is not None and storage is not None:
        # Deleted before the request commits: a storage failure rolls the row back with it.
        storage.delete(document.storage_key)
    return Response(status_code=204)
