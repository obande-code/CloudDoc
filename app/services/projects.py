"""Project and membership operations.

Every function assumes the caller has already been authenticated; role enforcement happens here so
it cannot be forgotten by an endpoint. Writes only ``flush``; the request-scoped session commits.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import AppError
from app.db.models import Membership, Project, User
from app.repositories import documents as document_repo
from app.repositories import projects as project_repo
from app.repositories import users as user_repo
from app.schemas.project import MemberAdd, MemberOut, ProjectCreate, ProjectOut, ProjectUpdate
from app.services.access import project_for_user
from app.services.documents import transition_document


def project_to_out(session: Session, project: Project, role: str | None) -> ProjectOut:
    return ProjectOut(
        id=str(project.id),
        name=project.name,
        description=project.description,
        role=role,
        member_count=project_repo.count_members(session, project.id),
        document_count=project_repo.count_documents(session, project.id),
        validation=project.validation or None,
        is_archived=project.is_archived,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def member_to_out(membership: Membership, user: User) -> MemberOut:
    return MemberOut(
        user_id=str(user.id),
        email=user.email,
        name=user.name,
        role=membership.role,
        created_at=membership.created_at,
    )


def list_projects_for_user(session: Session, user: User) -> list[tuple[Project, str | None]]:
    return project_repo.list_visible(session, user)


def create_project(session: Session, user: User, payload: ProjectCreate) -> ProjectOut:
    if project_repo.find_active_name(session, owner_id=user.id, name=payload.name) is not None:
        raise AppError(
            "DUPLICATE_PROJECT",
            f"You already own a project named '{payload.name}'.",
            field="name",
        )

    try:
        project = project_repo.create(
            session,
            name=payload.name,
            description=payload.description,
            owner_id=user.id,
            validation=payload.validation.model_dump() if payload.validation else {},
        )
        project_repo.add_membership(
            session,
            project_id=project.id,
            user_id=user.id,
            role="owner",
        )
    except IntegrityError as exc:
        raise AppError(
            "DUPLICATE_PROJECT",
            f"You already own a project named '{payload.name}'.",
            field="name",
        ) from exc

    return project_to_out(session, project, "owner")


def get_project(session: Session, user: User, project_id: str) -> ProjectOut:
    project, role = project_for_user(session, user, project_id)
    return project_to_out(session, project, role)


def update_project(
    session: Session, user: User, project_id: str, payload: ProjectUpdate
) -> ProjectOut:
    project, role = project_for_user(session, user, project_id, minimum="owner", for_update=True)
    if project.is_archived:
        raise AppError("PROJECT_ARCHIVED", "Archived projects cannot be modified.")

    changes = payload.model_dump(exclude_unset=True)

    if changes.get("name") is not None and changes["name"] != project.name:
        name = changes["name"]
        if (
            project_repo.find_active_name(
                session,
                owner_id=user.id,
                name=name,
                exclude_id=project.id,
            )
            is not None
        ):
            raise AppError(
                "DUPLICATE_PROJECT",
                f"You already own a project named '{name}'.",
                field="name",
            )
        project.name = name

    if "description" in changes:
        project.description = changes["description"]
    if "validation" in changes:
        project.validation = changes["validation"] or {}

    project.updated_at = utcnow()
    try:
        session.flush()
    except IntegrityError as exc:
        raise AppError(
            "DUPLICATE_PROJECT",
            "You already own an active project with this name.",
            field="name",
        ) from exc
    return project_to_out(session, project, role)


def archive_project(session: Session, user: User, project_id: str, confirm: str) -> None:
    project, _ = project_for_user(
        session, user, project_id, minimum="owner", for_update=True
    )
    if project.is_archived:
        return
    if confirm != project.name:
        raise AppError(
            "CONFIRMATION_MISMATCH",
            "Send the project name in 'confirm' to archive this project.",
            field="confirm",
        )

    for document in document_repo.list_active_for_project(session, project.id):
        if document.status != "archived":
            transition_document(
                session,
                document,
                "archived",
                actor_id=user.id,
                reason="project_archived",
                enforce=False,
            )

    project.is_archived = True
    project.updated_at = utcnow()
    session.flush()


def list_members(session: Session, user: User, project_id: str) -> list[MemberOut]:
    project, _ = project_for_user(session, user, project_id)
    return [
        member_to_out(membership, member_user)
        for membership, member_user in project_repo.list_members(session, project.id)
    ]


def add_member(session: Session, user: User, project_id: str, payload: MemberAdd) -> MemberOut:
    project, _ = project_for_user(session, user, project_id, minimum="owner", for_update=True)

    target = user_repo.get_by_email(session, payload.email)
    if target is None:
        raise AppError(
            "USER_NOT_FOUND",
            f"No account exists for {payload.email}.",
            field="email",
        )
    if project_repo.get_membership(session, project.id, target.id) is not None:
        raise AppError(
            "ALREADY_MEMBER",
            f"{target.email} is already a member of this project.",
            field="email",
        )

    try:
        membership = project_repo.add_membership(
            session,
            project_id=project.id,
            user_id=target.id,
            role=payload.role,
        )
    except IntegrityError as exc:
        raise AppError(
            "ALREADY_MEMBER",
            f"{target.email} is already a member of this project.",
            field="email",
        ) from exc
    return member_to_out(membership, target)


def update_member(
    session: Session, user: User, project_id: str, member_id: str, role: str
) -> MemberOut:
    project, _ = project_for_user(session, user, project_id, minimum="owner", for_update=True)
    target_id = _parse_member_id(member_id)
    membership = project_repo.get_membership(session, project.id, target_id)
    if membership is None:
        raise AppError("NOT_FOUND", "Membership not found.")
    if (
        membership.role == "owner"
        and role != "owner"
        and project_repo.count_owner_memberships(session, project.id) <= 1
    ):
        raise AppError(
            "LAST_OWNER",
            "A project must retain at least one owner.",
            field="role",
        )
    membership.role = role
    session.flush()

    target = membership.user
    return member_to_out(membership, target)


def remove_member(session: Session, user: User, project_id: str, member_id: str) -> None:
    project, _ = project_for_user(session, user, project_id, minimum="owner", for_update=True)
    target_id = _parse_member_id(member_id)
    membership = project_repo.get_membership(session, project.id, target_id)
    if membership is None:
        raise AppError("NOT_FOUND", "Membership not found.")
    if (
        membership.role == "owner"
        and project_repo.count_owner_memberships(session, project.id) <= 1
    ):
        raise AppError("LAST_OWNER", "A project must retain at least one owner.")
    project_repo.delete_membership(session, membership)


def _parse_member_id(value: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise AppError("NOT_FOUND", "Membership not found.") from exc
