"""Password hashing and JWT access tokens.

Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes. The iteration count is stored inside the
hash, so the cost can be raised without invalidating existing accounts: a successful login that
used an older cost is re-hashed by the identity service.

Access tokens are standard JWTs signed with HS256. They carry no authority on their own: the
bearer dependency re-loads the subject from PostgreSQL on every request and checks ``is_active``,
and project/document access is resolved from membership rows, never from a token claim.

The signing secret is application configuration (``CLOUDDOC_SECRET_KEY``), not a constant; see
``docs/security.md`` for the rotation and storage policy.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

import jwt

from app.core.errors import AppError

_HASH_ALGORITHM = "pbkdf2_sha256"
# OWASP's 2023 floor for PBKDF2-HMAC-SHA256. Raising this only costs one login's latency.
_HASH_ITERATIONS = 600_000
# Refuse hashes whose stored cost was tampered down; anything weaker than this is not trusted.
_MIN_ACCEPTED_ITERATIONS = 100_000
_JWT_ALGORITHM = "HS256"
_MAX_TOKEN_LENGTH = 4096
_REQUIRED_CLAIMS = ("sub", "iat", "exp", "jti", "iss", "aud")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _HASH_ITERATIONS)
    return f"{_HASH_ALGORITHM}${_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations_hex, salt_hex, digest_hex = encoded.split("$")
        if algorithm != _HASH_ALGORITHM:
            return False
        iterations = int(iterations_hex)
        if iterations < _MIN_ACCEPTED_ITERATIONS:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            iterations,
        )
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def password_needs_rehash(encoded: str) -> bool:
    """True when a stored hash predates the current algorithm or cost."""

    try:
        algorithm, iterations_hex, _, _ = encoded.split("$")
        return algorithm != _HASH_ALGORITHM or int(iterations_hex) != _HASH_ITERATIONS
    except (TypeError, ValueError):
        return True


def create_access_token(
    *,
    user_id: str,
    role: str,
    secret_key: str,
    ttl_seconds: int,
    issuer: str,
    audience: str,
) -> tuple[str, int]:
    """Create a signed JWT and return it with its lifetime in seconds."""

    issued_at = int(time.time())
    payload: dict[str, Any] = {
        "sub": user_id,
        "role": role,
        "typ": "access",
        "iss": issuer,
        "aud": audience,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
        "jti": secrets.token_hex(16),
    }
    token = jwt.encode(payload, secret_key, algorithm=_JWT_ALGORITHM)
    return token, ttl_seconds


def decode_access_token(
    token: str,
    *,
    secret_key: str,
    issuer: str,
    audience: str,
) -> dict[str, Any]:
    """Verify signature, issuer, audience and expiry, then return the claims."""

    if len(token) > _MAX_TOKEN_LENGTH:
        raise AppError("TOKEN_INVALID", "The access token is malformed.")

    try:
        payload = jwt.decode(
            token,
            secret_key,
            algorithms=[_JWT_ALGORITHM],
            audience=audience,
            issuer=issuer,
            options={"require": list(_REQUIRED_CLAIMS)},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError("TOKEN_EXPIRED", "The access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise AppError("TOKEN_INVALID", "The access token is invalid.") from exc

    if payload.get("typ") != "access" or not isinstance(payload.get("sub"), str):
        raise AppError("TOKEN_INVALID", "The access token is malformed.")
    return payload
