"""User data access."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import User


def get(session: Session, user_id: uuid.UUID) -> User | None:
    return session.get(User, user_id)


def get_by_email(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(User.email == email.lower()))


def create(
    session: Session,
    *,
    email: str,
    name: str,
    password_hash: str,
    role: str = "member",
) -> User:
    user = User(email=email.lower(), name=name, password_hash=password_hash, role=role)
    session.add(user)
    session.flush()
    return user
