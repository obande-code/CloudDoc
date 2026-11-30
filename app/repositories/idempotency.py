"""Idempotency-key data access."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models import IdempotencyKey

IDEMPOTENCY_TTL = timedelta(hours=24)


def get(session: Session, key: str) -> IdempotencyKey | None:
    return session.get(IdempotencyKey, key)


def put(
    session: Session,
    *,
    key: str,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    response_status: int,
    response_body: dict[str, Any],
    request_hash: str | None = None,
) -> None:
    session.add(
        IdempotencyKey(
            key=key,
            user_id=user_id,
            project_id=project_id,
            request_hash=request_hash,
            response_status=response_status,
            response_body=response_body,
            expires_at=utcnow() + IDEMPOTENCY_TTL,
        )
    )
    session.flush()
