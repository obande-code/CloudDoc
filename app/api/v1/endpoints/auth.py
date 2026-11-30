"""Identity endpoints.

Registration, login, refresh and logout. Login failures stay deliberately generic and are
throttled; refresh tokens are single-use and rotate on every call.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.deps import CurrentClaims, CurrentUser, SessionDep, SettingsDep
from app.core.config import Settings
from app.core.errors import AppError
from app.core.rate_limit import Limiter, client_ip
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserOut,
)
from app.schemas.common import ErrorEnvelope
from app.services import tokens as token_service
from app.services.users import authenticate_user, register_user, to_user_out

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _limiter(request: Request) -> Limiter:
    return request.app.state.auth_limiter


def _client_key(request: Request, settings: Settings, scope: str) -> str:
    return f"{scope}|{client_ip(request, trust_forwarded_for=settings.trust_forwarded_for)}"


def _enforce(limiter: Limiter, key: str) -> None:
    retry_after = limiter.retry_after(key)
    if retry_after is not None:
        raise AppError(
            "RATE_LIMITED",
            "Too many attempts; retry later.",
            details={"retry_after": retry_after},
            headers={"Retry-After": str(retry_after)},
        )


def _token_response(pair: token_service.TokenPair) -> TokenResponse:
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=pair.expires_in,
        refresh_expires_in=pair.refresh_expires_in,
    )


@router.post(
    "/register",
    status_code=201,
    response_model=UserOut,
    summary="Register an account",
    description=(
        "Create a `member` account. Passwords must be at least 10 characters and contain a "
        "letter and a digit. Email addresses are unique and case-insensitive. Registration is "
        "rate limited per client IP."
    ),
    responses={
        409: {"model": ErrorEnvelope, "description": "Email already registered"},
        429: {"model": ErrorEnvelope, "description": "Too many registration attempts"},
    },
)
def register(
    payload: RegisterRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> UserOut:
    limiter = _limiter(request)
    key = _client_key(request, settings, "register")
    if settings.rate_limit_enabled:
        _enforce(limiter, key)

    user = register_user(session, payload)

    if settings.rate_limit_enabled:
        limiter.record(key)
    return to_user_out(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Log in",
    description=(
        "Exchange credentials for a signed JWT access token (HS256, 15 minutes by default) and "
        "a single-use refresh token (7 days by default). Failed attempts return the same generic "
        "`INVALID_CREDENTIALS` error so accounts cannot be enumerated, and repeated failures "
        "from one client are throttled with `429` and a `Retry-After` header."
    ),
    responses={
        401: {"model": ErrorEnvelope, "description": "Invalid credentials"},
        429: {"model": ErrorEnvelope, "description": "Too many failed attempts"},
    },
)
def login(
    payload: LoginRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> TokenResponse:
    limiter = _limiter(request)
    address = client_ip(request, trust_forwarded_for=settings.trust_forwarded_for)
    key = f"login|{address}|{payload.email}"
    if settings.rate_limit_enabled:
        _enforce(limiter, key)

    try:
        user = authenticate_user(session, payload.email, payload.password)
    except AppError:
        if settings.rate_limit_enabled:
            limiter.record(key)
        raise

    if settings.rate_limit_enabled:
        limiter.reset(key)

    return _token_response(token_service.issue_tokens(session, user, settings))


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rotate a refresh token",
    description=(
        "Exchange a refresh token for a new access/refresh pair. The presented token is consumed "
        "immediately. Reusing a consumed token revokes the whole session family and returns "
        "`401 TOKEN_REVOKED`."
    ),
    responses={
        401: {"model": ErrorEnvelope, "description": "Invalid, expired, used or revoked token"}
    },
)
def refresh(
    payload: RefreshRequest,
    session: SessionDep,
    settings: SettingsDep,
) -> TokenResponse:
    return _token_response(
        token_service.rotate_refresh_token(session, payload.refresh_token, settings)
    )


@router.post(
    "/logout",
    status_code=204,
    response_class=Response,
    summary="Log out",
    description=(
        "Invalidates the presented access token immediately and, when `refresh_token` is "
        "supplied, revokes that refresh-token family so it cannot be rotated again."
    ),
    responses={
        204: {"description": "Session revoked"},
        401: {"model": ErrorEnvelope, "description": "Missing or invalid access token"},
    },
)
def logout(
    user: CurrentUser,
    claims: CurrentClaims,
    session: SessionDep,
    payload: LogoutRequest | None = None,
) -> Response:
    token_service.revoke_session(
        session,
        user=user,
        access_claims=claims,
        refresh_token=payload.refresh_token if payload else None,
    )
    return Response(status_code=204)


@router.get(
    "/me",
    response_model=UserOut,
    summary="Read the current user",
    responses={401: {"model": ErrorEnvelope, "description": "Missing or invalid token"}},
)
def read_me(user: CurrentUser) -> UserOut:
    return to_user_out(user)
