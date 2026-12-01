"""Cleanup of objects whose direct upload was never confirmed."""

from __future__ import annotations

from datetime import timedelta

from app.core.clock import utcnow
from app.core.errors import AppError
from app.db.models import Document, Project, StatusEvent, User
from app.repositories.documents import create_pending
from app.services.uploads import purge_expired_uploads
from app.worker import celery_app
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session


class FakeStorage:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete(self, key: str) -> None:
        self.deleted.append(key)


class FailingStorage(FakeStorage):
    def delete(self, key: str) -> None:
        raise AppError("STORAGE_UNAVAILABLE", "storage is down")


def _seed(engine: Engine, *, key: str, expires_in_minutes: int):
    with Session(engine) as session:
        user = User(email=f"{key}@example.com", name="Cleanup", password_hash="x")
        session.add(user)
        session.flush()
        project = Project(name=f"Project {key}", owner_id=user.id)
        session.add(project)
        session.flush()
        document = create_pending(
            session,
            project_id=project.id,
            uploaded_by=user.id,
            filename="pending.pdf",
            mime_type="application/pdf",
            size_bytes=10,
            storage_key=key,
            storage_bucket="clouddoc-test",
            upload_expires_at=utcnow() + timedelta(minutes=expires_in_minutes),
        )
        session.commit()
        return document.id


def test_purge_archives_expired_uploads_and_deletes_objects(database_engine, clean_database):
    expired_id = _seed(database_engine, key="expired", expires_in_minutes=-5)
    future_id = _seed(database_engine, key="future", expires_in_minutes=30)
    storage = FakeStorage()

    with Session(database_engine) as session:
        result = purge_expired_uploads(session, storage=storage)
        session.commit()

    assert result.as_dict() == {"scanned": 1, "purged": 1, "failed": 0}
    assert storage.deleted == ["expired"]

    with Session(database_engine) as session:
        expired = session.get(Document, expired_id)
        future = session.get(Document, future_id)
        assert expired.status == "archived"
        assert expired.deleted_at is not None
        assert future.status == "uploaded"
        assert future.deleted_at is None

        reasons = session.scalars(
            select(StatusEvent.reason_code).where(StatusEvent.document_id == expired_id)
        ).all()
        assert "upload_expired" in reasons


def test_storage_failure_leaves_the_row_pending_for_the_next_sweep(
    database_engine, clean_database
):
    expired_id = _seed(database_engine, key="retry", expires_in_minutes=-1)

    with Session(database_engine) as session:
        result = purge_expired_uploads(session, storage=FailingStorage())

    assert result.as_dict() == {"scanned": 1, "purged": 0, "failed": 1}
    with Session(database_engine) as session:
        document = session.get(Document, expired_id)
        assert document.status == "uploaded"
        assert document.deleted_at is None


def test_beat_schedule_registers_the_cleanup_task():
    entry = celery_app.conf.beat_schedule["purge-expired-uploads"]

    assert entry["task"] == "clouddoc.purge_expired_uploads"
    assert float(entry["schedule"]) >= 60
