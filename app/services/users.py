"""Registration, authentication and password policy."""

from __future__ import annotations

import secrets
from functools import lru_cache

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import hash_password, password_needs_rehash, verify_password
from app.db.models import User
from app.repositories import users as user_repo
from app.schemas.auth import RegisterRequest, UserOut

PASSWORD_MIN_LENGTH = 10


def validate_password(password: str) -> None:
    """Raise ``PASSWORD_TOO_WEAK`` with the unmet requirements."""

    problems: list[str] = []
    if len(password) < PASSWORD_MIN_LENGTH:
        problems.append(f"at least {PASSWORD_MIN_LENGTH} characters")
    if not any(character.isalpha() for character in password):
        problems.append("at least one letter")
    if not any(character.isdigit() for character in password):
        problems.append("at least one digit")
    if problems:
        raise AppError(
            "PASSWORD_TOO_WEAK",
            "Password must contain " + ", ".join(problems) + ".",
            field="password",
            details={
                "min_length": PASSWORD_MIN_LENGTH,
                "requirements": ["letter", "digit"],
            },
        )


def register_user(session: Session, payload: RegisterRequest) -> User:
    validate_password(payload.password)

    if user_repo.get_by_email(session, payload.email) is not None:
        raise AppError(
            "EMAIL_TAKEN",
            "An account with this email already exists.",
            field="email",
        )

    try:
        return user_repo.create(
            session,
            email=payload.email,
            name=payload.name,
            password_hash=hash_password(payload.password),
        )
    except IntegrityError as exc:
        # The unique index is the authority; this covers two registrations racing.
        raise AppError(
            "EMAIL_TAKEN",
            "An account with this email already exists.",
            field="email",
        ) from exc


@lru_cache(maxsize=1)
def _decoy_hash() -> str:
    """A hash of random bytes, verified against when the account does not exist.

    This keeps the unknown-email path as expensive as a wrong password, so response time does not
    reveal whether an address is registered.
    """

    return hash_password(secrets.token_urlsafe(24))


def authenticate_user(session: Session, email: str, password: str) -> User:
    user = user_repo.get_by_email(session, email)
    stored_hash = user.password_hash if user is not None else _decoy_hash()
    password_ok = verify_password(password, stored_hash)

    if user is None or not user.is_active or not password_ok:
        # One message for every failure so the endpoint cannot enumerate accounts.
        raise AppError("INVALID_CREDENTIALS", "Email or password is incorrect.")

    if password_needs_rehash(user.password_hash):
        # Transparently upgrade hashes issued under an older iteration count.
        user.password_hash = hash_password(password)
    return user


def to_user_out(user: User) -> UserOut:
    return UserOut(
        id=str(user.id),
        email=user.email,
        name=user.name,
        role=user.role,
        created_at=user.created_at,
    )
