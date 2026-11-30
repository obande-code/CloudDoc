"""Document endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, PageParamsDep, SessionDep, SettingsDep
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
    HistoryPage,
)
from app.services import documents as document_service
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
    response_class=Response,
    responses={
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
    return Response(
        content=document.content,
        media_type=document.mime_type,
        headers={
            "Content-Disposition": document_service.content_disposition(document.filename),
            "Content-Length": str(document.size_bytes),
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
        "becomes `archived` and disappears from reads and listings."
    ),
    responses={204: {"description": "Document soft-deleted"}},
)
def delete_document(document_id: str, user: CurrentUser, session: SessionDep) -> Response:
    document, _, _ = document_for_user(session, user, document_id, minimum="owner")
    document_service.soft_delete_document(session, user.id, document)
    return Response(status_code=204)
