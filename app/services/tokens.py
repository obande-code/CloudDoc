"""Access- and refresh-token lifecycle.

Access tokens are stateless HS256 JWTs with a short TTL. Refresh tokens are opaque 256-bit
values; the database stores only a SHA-256 hash, so a database leak cannot be replayed.

Refresh tokens are single-use and grouped into a family created by one login. Every successful
refresh rotates the token and links old to new. Presenting a token that has already been rotated
or revoked is treated as theft and revokes the entire family, including the token the legitimate
client currently holds. Logout denylists the presented access token's ``jti`` and revokes the
refresh family.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import create_access_token
from app.db.models import User
from app.repositories import tokens as token_repo
from app.repositories import users as user_repo

REFRESH_TOKEN_BYTES = 32


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    refresh_expires_in: int


def _hash_refresh(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_refresh_token() -> str:
    return secrets.token_urlsafe(REFRESH_TOKEN_BYTES)


def _access_token(user: User, settings: Settings) -> tuple[str, int]:
    return create_access_token(
        user_id=str(user.id),
        role=user.role,
        secret_key=settings.secret_key,
        ttl_seconds=settings.access_token_ttl_seconds,
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
    )


def issue_tokens(session: Session, user: User, settings: Settings) -> TokenPair:
    """Start a new session: a fresh access token plus the first refresh token of a new family."""

    access, expires_in = _access_token(user, settings)
    refresh = _new_refresh_token()
    token_repo.add_refresh(
        session,
        user_id=user.id,
        family_id=uuid.uuid4(),
        token_hash=_hash_refresh(refresh),
        expires_at=utcnow() + timedelta(seconds=settings.refresh_token_ttl_seconds),
    )
    return TokenPair(access, refresh, expires_in, settings.refresh_token_ttl_seconds)


def rotate_refresh_token(session: Session, presented: str, settings: Settings) -> TokenPair:
    """Exchange a refresh token for a new pair, invalidating the presented token."""

    record = token_repo.get_refresh(session, _hash_refresh(presented), for_update=True)
    if record is None:
        raise AppError("TOKEN_INVALID", "The refresh token is invalid.")

    now = utcnow()
    if record.revoked_at is not None or record.rotated_at is not None:
        # Redemption is single-use. A second attempt means the token leaked: cut the family.
        token_repo.revoke_family(session, record.family_id, now=now)
        raise AppError(
            "TOKEN_REVOKED",
            "The refresh token has already been used or revoked.",
            persist_changes=True,
        )
    if record.expires_at <= now:
        raise AppError("TOKEN_EXPIRED", "The refresh token has expired.")

    user = user_repo.get(session, record.user_id)
    if user is None or not user.is_active:
        token_repo.revoke_family(session, record.family_id, now=now)
        raise AppError("TOKEN_REVOKED", "The session is no longer valid.", persist_changes=True)

    access, expires_in = _access_token(user, settings)
    replacement = _new_refresh_token()
    replacement_record = token_repo.add_refresh(
        session,
        user_id=user.id,
        family_id=record.family_id,
        token_hash=_hash_refresh(replacement),
        expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
    )
    record.rotated_at = now
    record.replaced_by_id = replacement_record.id
    return TokenPair(access, replacement, expires_in, settings.refresh_token_ttl_seconds)


def revoke_session(
    session: Session,
    *,
    user: User,
    access_claims: dict[str, Any],
    refresh_token: str | None,
) -> None:
    """Log out: denylist the current access token and revoke its refresh family."""

    expires_at = datetime.fromtimestamp(int(access_claims["exp"]), tz=UTC)
    token_repo.add_access_revocation(
        session,
        jti=str(access_claims["jti"]),
        user_id=user.id,
        expires_at=expires_at,
    )

    if not refresh_token:
        return
    record = token_repo.get_refresh(session, _hash_refresh(refresh_token), for_update=True)
    if record is not None and record.user_id == user.id:
        token_repo.revoke_family(session, record.family_id, now=utcnow())
