"""Refresh-token and access-revocation data access."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import AccessTokenRevocation, RefreshToken


def add_refresh(
    session: Session,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    token_hash: str,
    expires_at: datetime,
) -> RefreshToken:
    token = RefreshToken(
        user_id=user_id,
        family_id=family_id,
        token_hash=token_hash,
        expires_at=expires_at,
    )
    session.add(token)
    session.flush()
    return token


def get_refresh(
    session: Session, token_hash: str, *, for_update: bool = False
) -> RefreshToken | None:
    statement = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def revoke_family(session: Session, family_id: uuid.UUID, *, now: datetime) -> None:
    """Revoke every still-live token in a family (reuse detection or logout)."""

    session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


def add_access_revocation(
    session: Session,
    *,
    jti: str,
    user_id: uuid.UUID,
    expires_at: datetime,
) -> None:
    """Denylist an access token until its natural expiry; repeated logouts are harmless."""

    session.execute(
        pg_insert(AccessTokenRevocation)
        .values(jti=jti, user_id=user_id, expires_at=expires_at)
        .on_conflict_do_nothing(index_elements=["jti"])
    )


def is_access_revoked(session: Session, jti: str) -> bool:
    return (
        session.scalar(select(AccessTokenRevocation.jti).where(AccessTokenRevocation.jti == jti))
        is not None
    )
