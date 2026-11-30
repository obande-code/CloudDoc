"""Project and membership data access."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models import Document, Membership, Project, User


def get(session: Session, project_id: uuid.UUID, *, for_update: bool = False) -> Project | None:
    statement = select(Project).where(Project.id == project_id)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def get_membership(
    session: Session, project_id: uuid.UUID, user_id: uuid.UUID
) -> Membership | None:
    return session.get(Membership, (project_id, user_id))


def list_visible(session: Session, user: User) -> list[tuple[Project, str | None]]:
    """Projects the user may see, newest first, with the user's role where it exists."""

    if user.role == "admin":
        projects = list(
            session.scalars(select(Project).order_by(Project.created_at.desc(), Project.id))
        )
        roles = dict(
            session.execute(
                select(Membership.project_id, Membership.role).where(
                    Membership.user_id == user.id
                )
            ).all()
        )
        return [(project, roles.get(project.id)) for project in projects]

    rows = session.execute(
        select(Project, Membership.role)
        .join(Membership, Membership.project_id == Project.id)
        .where(Membership.user_id == user.id)
        .order_by(Project.created_at.desc(), Project.id)
    ).all()
    return [(project, role) for project, role in rows]


def find_active_name(
    session: Session,
    *,
    owner_id: uuid.UUID,
    name: str,
    exclude_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    statement = select(Project.id).where(
        Project.owner_id == owner_id,
        func.lower(Project.name) == name.lower(),
        Project.is_archived.is_(False),
    )
    if exclude_id is not None:
        statement = statement.where(Project.id != exclude_id)
    return session.scalar(statement)


def create(
    session: Session,
    *,
    name: str,
    description: str | None,
    owner_id: uuid.UUID,
    validation: dict[str, Any],
) -> Project:
    project = Project(
        name=name,
        description=description,
        owner_id=owner_id,
        validation=validation,
    )
    session.add(project)
    session.flush()
    return project


def add_membership(
    session: Session,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str,
) -> Membership:
    membership = Membership(
        project_id=project_id,
        user_id=user_id,
        role=role,
        created_at=utcnow(),
    )
    session.add(membership)
    session.flush()
    return membership


def list_members(session: Session, project_id: uuid.UUID) -> list[tuple[Membership, User]]:
    return list(
        session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.project_id == project_id)
            .order_by(Membership.created_at, Membership.user_id)
        ).all()
    )


def count_members(session: Session, project_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(Membership).where(Membership.project_id == project_id)
        )
        or 0
    )


def count_owner_memberships(session: Session, project_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.project_id == project_id, Membership.role == "owner")
        )
        or 0
    )


def count_documents(session: Session, project_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.project_id == project_id, Document.deleted_at.is_(None))
        )
        or 0
    )


def delete_membership(session: Session, membership: Membership) -> None:
    session.delete(membership)
    session.flush()
