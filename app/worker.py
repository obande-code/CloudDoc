"""Celery application for asynchronous document work.

The API does not enqueue work yet; this module exists so the Compose worker can start, connect to
Redis, and be health-checked before the processing tasks (T-041+) land. Task modules should import
``celery_app`` from here and register handlers with ``@celery_app.task``.

Run it with::

    celery -A app.worker.celery_app worker --loglevel=INFO
"""

from __future__ import annotations

import logging

from celery import Celery

from app.core.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.services.uploads import purge_expired_uploads
from app.storage.s3 import S3Storage

logger = logging.getLogger(__name__)

_settings = get_settings()

celery_app = Celery("clouddoc", broker=_settings.celery_broker_url)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    task_time_limit=600,
    task_soft_time_limit=540,
)

# Beat drives the cost-control sweep for objects left behind by unconfirmed uploads. It runs as
# its own process (the compose `beat` service) so scaling workers never duplicates the schedule.
celery_app.conf.beat_schedule = {
    "purge-expired-uploads": {
        "task": "clouddoc.purge_expired_uploads",
        "schedule": float(_settings.upload_cleanup_interval_seconds),
    }
}


@celery_app.task(name="clouddoc.ping")
def ping() -> str:
    """Liveness smoke task used by tests and manual broker checks."""

    return "pong"


@celery_app.task(name="clouddoc.purge_expired_uploads")
def purge_expired_uploads_task() -> dict[str, int]:
    """Delete objects for tickets that expired before confirmation.

    Returns ``{scanned, purged, failed}``. Runs on the beat schedule; safe to invoke manually.
    """

    settings = get_settings()
    storage = S3Storage.from_settings(settings)
    if storage is None:
        logger.warning("Skipping upload cleanup: no object storage bucket configured.")
        return {"scanned": 0, "purged": 0, "failed": 0}

    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    try:
        with session_factory() as session:
            result = purge_expired_uploads(session, storage=storage)
            session.commit()
    finally:
        engine.dispose()
        storage.close()

    logger.info(
        "Upload cleanup finished: scanned=%s purged=%s failed=%s",
        result.scanned,
        result.purged,
        result.failed,
    )
    return result.as_dict()
