"""Project membership resolution.

Authorization is one predicate: the caller's membership in the project that owns the resource.
Non-members receive ``404`` rather than ``403`` so the API never leaks the existence of a project
they cannot see (``docs/api-capabilities.md`` §3).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Document, Project, User
from app.repositories import documents as document_repo
from app.repositories import projects as project_repo

ROLE_RANK: dict[str, int] = {"viewer": 1, "editor": 2, "owner": 3}


def parse_uuid(value: str | UUID) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise AppError("NOT_FOUND", "Resource not found.") from exc


def project_for_user(
    session: Session,
    user: User,
    project_id: str | UUID,
    *,
    minimum: str = "viewer",
    for_update: bool = False,
) -> tuple[Project, str | None]:
    project = project_repo.get(session, parse_uuid(project_id), for_update=for_update)
    if project is None:
        raise AppError("NOT_FOUND", "Project not found.")

    membership = project_repo.get_membership(session, project.id, user.id)
    if user.role == "admin":
        return project, membership.role if membership else None

    if membership is None:
        raise AppError("NOT_FOUND", "Project not found.")
    if ROLE_RANK[membership.role] < ROLE_RANK[minimum]:
        raise AppError(
            "FORBIDDEN_ROLE",
            f"This action requires the project {minimum} role.",
            details={"required_role": minimum, "current_role": membership.role},
        )
    return project, membership.role


def document_for_user(
    session: Session,
    user: User,
    document_id: str | UUID,
    *,
    minimum: str = "viewer",
) -> tuple[Document, Project, str | None]:
    document = document_repo.get(session, parse_uuid(document_id))
    if document is None:
        raise AppError("NOT_FOUND", "Document not found.")

    project, role = project_for_user(session, user, document.project_id, minimum=minimum)
    return document, project, role
