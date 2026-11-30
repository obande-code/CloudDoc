"""Celery application for asynchronous document work.

The API does not enqueue work yet; this module exists so the Compose worker can start, connect to
Redis, and be health-checked before the processing tasks (T-041+) land. Task modules should import
``celery_app`` from here and register handlers with ``@celery_app.task``.

Run it with::

    celery -A app.worker.celery_app worker --loglevel=INFO
"""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings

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


@celery_app.task(name="clouddoc.ping")
def ping() -> str:
    """Liveness smoke task used by tests and manual broker checks."""

    return "pong"
