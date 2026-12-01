"""Presigned direct-upload flow, exercised against an in-memory storage fake."""

from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from app.core.clock import utcnow
from app.core.config import Settings
from app.db.models import Document
from app.main import create_app
from app.storage.s3 import PresignedPost, PresignedUrl, StoredObject
from fastapi.testclient import TestClient

TEST_DATABASE_URL = os.environ.get(
    "CLOUDDOC_TEST_DATABASE_URL",
    "postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc_test",
)
PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


class FakeStorage:
    bucket = "clouddoc-test"

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.deleted: list[str] = []
        self.last_key: str | None = None

    def presign_post(
        self, *, key: str, content_type: str, content_length: int
    ) -> PresignedPost:
        self.last_key = key
        return PresignedPost(
            url="https://storage.test/upload",
            fields={
                "key": key,
                "Content-Type": content_type,
                "policy": f"range:{content_length}",
            },
            expires_at=utcnow() + timedelta(minutes=15),
        )

    def presign_get(
        self,
        *,
        key: str,
        content_disposition: str | None = None,
        content_type: str | None = None,
    ) -> PresignedUrl:
        return PresignedUrl(
            url=f"https://storage.test/{key}?signature=get",
            expires_at=utcnow() + timedelta(minutes=5),
        )

    def head(self, key: str) -> StoredObject | None:
        if key not in self.objects:
            return None
        data, content_type = self.objects[key]
        return StoredObject(
            size_bytes=len(data),
            content_type=content_type,
            etag=hashlib.md5(data).hexdigest(),  # noqa: S324 - S3 ETag shape, not security
        )

    def read(self, key: str, *, limit: int) -> bytes:
        return self.objects[key][0][: limit + 1]

    def delete(self, key: str) -> None:
        self.deleted.append(key)
        self.objects.pop(key, None)

    def close(self) -> None:  # pragma: no cover - lifecycle symmetry with S3Storage
        pass


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "test",
        "secret_key": "test-secret-key-0123456789abcdef",
        "database_url": TEST_DATABASE_URL,
        "rate_limit_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def storage_client(clean_database: None):
    application = create_app(_settings())
    fake = FakeStorage()
    application.state.storage = fake
    with TestClient(application) as client:
        yield client, fake


@pytest.fixture
def quota_client(clean_database: None):
    application = create_app(_settings(s3_max_project_bytes=16))
    fake = FakeStorage()
    application.state.storage = fake
    with TestClient(application) as client:
        yield client, fake


@pytest.fixture
def user_quota_client(clean_database: None):
    # Room for one document, but not for a second one in another project.
    application = create_app(_settings(s3_max_user_bytes=len(PDF) + 10))
    fake = FakeStorage()
    application.state.storage = fake
    with TestClient(application) as client:
        yield client, fake


def _session(client: TestClient) -> dict[str, str]:
    client.post(
        "/api/v1/auth/register",
        json={"email": "uploader@example.com", "password": "correct-horse-9", "name": "Uploader"},
    )
    token = client.post(
        "/api/v1/auth/login",
        json={"email": "uploader@example.com", "password": "correct-horse-9"},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _project(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.post(
        "/api/v1/projects", json={"name": "Direct Uploads"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


def _ticket(
    client: TestClient,
    headers: dict[str, str],
    project_id: str,
    *,
    filename: str = "invoice.pdf",
    mime_type: str = "application/pdf",
    size_bytes: int = len(PDF),
):
    return client.post(
        f"/api/v1/projects/{project_id}/documents/uploads",
        headers=headers,
        json={"filename": filename, "mime_type": mime_type, "size_bytes": size_bytes},
    )


def test_ticket_requires_configured_storage(client, account, project_factory):
    project = project_factory(account["headers"])
    response = _ticket(client, account["headers"], project["id"])

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "STORAGE_UNAVAILABLE"


def test_direct_upload_round_trip(storage_client):
    client, storage = storage_client
    headers = _session(client)
    project = _project(client, headers)

    ticket = _ticket(client, headers, project["id"])
    assert ticket.status_code == 201, ticket.text
    body = ticket.json()
    assert body["method"] == "POST"
    assert body["fields"]["Content-Type"] == "application/pdf"
    assert body["fields"]["policy"] == f"range:{len(PDF)}"
    assert body["document"]["status"] == "uploaded"
    assert body["document"]["checksum"] is None
    assert body["document"]["size_bytes"] == len(PDF)
    document_id = body["document"]["id"]
    key = storage.last_key
    assert key is not None and key.endswith("/invoice.pdf")

    # The client PUTs straight to storage, not through the API.
    storage.objects[key] = (PDF, "application/pdf")

    confirmed = client.post(
        f"/api/v1/documents/{document_id}/upload/complete", headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    document = confirmed.json()
    assert document["status"] == "queued"
    assert document["revision"] == 3
    assert document["size_bytes"] == len(PDF)
    assert document["checksum"] == f"sha256:{hashlib.sha256(PDF).hexdigest()}"
    assert document["upload_expires_at"] is None

    history = client.get(
        f"/api/v1/documents/{document_id}/history", headers=headers
    ).json()["results"]
    assert [event["reason"] for event in history] == [
        "upload_ticket_issued",
        "upload_received",
        "upload_validated",
    ]

    validation = client.get(
        f"/api/v1/documents/{document_id}/validation", headers=headers
    ).json()
    assert {item["rule"] for item in validation["results"]} == {
        "file.present",
        "file.size",
        "file.mime_type",
        "file.checksum",
    }

    download = client.get(
        f"/api/v1/documents/{document_id}/download-url", headers=headers
    )
    assert download.status_code == 200
    assert download.json()["url"].startswith("https://storage.test/")
    assert download.json()["checksum"] == document["checksum"]

    # The content endpoint explains that object-backed bytes need the presigned endpoint.
    content = client.get(
        f"/api/v1/documents/{document_id}/content", headers=headers
    )
    assert content.status_code == 409
    assert content.json()["error"]["code"] == "OBJECT_NOT_STORED"

    deleted = client.delete(f"/api/v1/documents/{document_id}", headers=headers)
    assert deleted.status_code == 204
    assert key in storage.deleted


def test_confirmation_rejects_a_missing_object(storage_client):
    client, _ = storage_client
    headers = _session(client)
    project = _project(client, headers)
    document_id = _ticket(client, headers, project["id"]).json()["document"]["id"]

    response = client.post(
        f"/api/v1/documents/{document_id}/upload/complete", headers=headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "OBJECT_MISSING"


def test_confirmation_checks_magic_bytes_and_discards_the_object(storage_client):
    client, storage = storage_client
    headers = _session(client)
    project = _project(client, headers)
    document_id = _ticket(client, headers, project["id"]).json()["document"]["id"]
    key = storage.last_key
    # Same length and declared type as the ticket, but PNG magic bytes: only content sniffing can
    # reject this one.
    storage.objects[key] = (PNG.ljust(len(PDF), b"\x00"), "application/pdf")

    response = client.post(
        f"/api/v1/documents/{document_id}/upload/complete", headers=headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "MIME_MISMATCH"
    assert key in storage.deleted
    assert key not in storage.objects


def test_expired_ticket_cannot_be_confirmed(storage_client):
    client, storage = storage_client
    headers = _session(client)
    project = _project(client, headers)
    document_id = _ticket(client, headers, project["id"]).json()["document"]["id"]
    storage.objects[storage.last_key] = (PDF, "application/pdf")

    with client.app.state.session_factory() as session:
        document = session.get(Document, UUID(document_id))
        document.upload_expires_at = utcnow() - timedelta(minutes=1)
        session.commit()

    response = client.post(
        f"/api/v1/documents/{document_id}/upload/complete", headers=headers
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "UPLOAD_EXPIRED"


def test_project_storage_quota_blocks_new_tickets(quota_client):
    client, _ = quota_client
    headers = _session(client)
    project = _project(client, headers)

    response = _ticket(client, headers, project["id"], size_bytes=len(PDF))

    assert response.status_code == 507
    payload = response.json()["error"]
    assert payload["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert payload["details"]["scope"] == "project"
    assert payload["details"]["limit_bytes"] == 16


def test_user_quota_spans_projects(user_quota_client):
    client, _ = user_quota_client
    headers = _session(client)
    first = _project(client, headers)
    second = client.post(
        "/api/v1/projects", json={"name": "Second Project"}, headers=headers
    ).json()

    assert _ticket(client, headers, first["id"]).status_code == 201

    blocked = _ticket(client, headers, second["id"])

    assert blocked.status_code == 507
    payload = blocked.json()["error"]
    assert payload["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert payload["details"]["scope"] == "user"
    assert payload["details"]["used_bytes"] == len(PDF)


def test_viewer_cannot_request_an_upload_ticket(storage_client, auth_headers):
    client, _ = storage_client
    owner = _session(client)
    project = _project(client, owner)

    client.post(
        "/api/v1/auth/register",
        json={"email": "viewer@example.com", "password": "correct-horse-9", "name": "Viewer"},
    )
    client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"email": "viewer@example.com", "role": "viewer"},
        headers=owner,
    )
    viewer = auth_headers(email="viewer@example.com")

    response = _ticket(client, viewer, project["id"])

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN_ROLE"
