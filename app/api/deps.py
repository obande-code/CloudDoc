"""Dependencies shared by the route modules.

``get_session`` is the transaction boundary for every request: the session is committed once the
response is produced, rolled back if any exception escapes, and always closed.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.core.pagination import PageParams, page_params
from app.core.security import decode_access_token
from app.db.models import User
from app.repositories import tokens as token_repo
from app.repositories import users as user_repo
from app.storage.s3 import S3Storage

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Access token from POST /api/v1/auth/login.",
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
        session.commit()
    except AppError as exc:
        # Normally a failed request changes nothing. Reuse detection is the exception: the
        # family revocation must outlive the 401 it produces.
        if exc.persist_changes:
            session.commit()
        else:
            session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_access_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError("NOT_AUTHENTICATED", "Provide a Bearer access token.")

    return decode_access_token(
        credentials.credentials,
        secret_key=settings.secret_key,
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
    )


def get_current_user(
    claims: Annotated[dict[str, Any], Depends(get_access_claims)],
    session: Annotated[Session, Depends(get_session)],
) -> User:
    try:
        user_id = UUID(str(claims["sub"]))
    except (TypeError, ValueError) as exc:
        raise AppError("TOKEN_INVALID", "The access token subject is invalid.") from exc

    user = user_repo.get(session, user_id)
    if user is None or not user.is_active:
        raise AppError("TOKEN_INVALID", "The access token subject is not an active user.")
    if token_repo.is_access_revoked(session, str(claims["jti"])):
        raise AppError("TOKEN_REVOKED", "This access token has been revoked.")
    return user


def get_storage(request: Request) -> S3Storage | None:
    """The process-wide object-storage adapter, or ``None`` when no bucket is configured."""

    return getattr(request.app.state, "storage", None)


def require_storage(storage: S3Storage | None) -> S3Storage:
    if storage is None:
        raise AppError(
            "STORAGE_UNAVAILABLE",
            "Object storage is not configured for this deployment.",
        )
    return storage


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
StorageDep = Annotated[S3Storage | None, Depends(get_storage)]
SessionDep = Annotated[Session, Depends(get_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]
CurrentClaims = Annotated[dict[str, Any], Depends(get_access_claims)]
PageParamsDep = Annotated[PageParams, Depends(page_params)]
