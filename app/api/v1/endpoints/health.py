"""Operations endpoints."""

from __future__ import annotations

import time

from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import SettingsDep
from app.schemas.common import HealthStatus

router = APIRouter(tags=["Operations"])


@router.get(
    "/healthz",
    response_model=HealthStatus,
    summary="Liveness probe",
    description="Returns 200 while the process can serve requests.",
)
def healthz(settings: SettingsDep) -> HealthStatus:
    return HealthStatus(
        status="ok",
        version=settings.app_version,
        checks={"process": {"ok": True}},
    )


@router.get(
    "/readyz",
    response_model=HealthStatus,
    summary="Readiness probe",
    description=(
        "Verifies the process can reach PostgreSQL. Redis and object storage checks arrive with "
        "those adapters."
    ),
    responses={503: {"model": HealthStatus, "description": "A dependency is unavailable"}},
)
def readyz(request: Request, settings: SettingsDep, response: Response) -> HealthStatus:
    started = time.perf_counter()
    try:
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        response.status_code = 503
        return HealthStatus(
            status="unavailable",
            version=settings.app_version,
            checks={"database": {"ok": False, "error": type(exc).__name__}},
        )

    latency_ms = round((time.perf_counter() - started) * 1000, 3)
    return HealthStatus(
        status="ok",
        version=settings.app_version,
        checks={"database": {"ok": True, "latency_ms": latency_ms}},
    )
