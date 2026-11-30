"""Engine and session factory construction."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings


def build_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        echo=settings.database_echo,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_pre_ping=settings.database_pool_pre_ping,
        # Return timestamptz values in UTC regardless of the server/session default.
        connect_args={"options": "-c timezone=UTC"},
        future=True,
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False keeps loaded DTO source objects usable after the request commits.
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
