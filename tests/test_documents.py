from __future__ import annotations

import pytest

PDF = (
    b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
)


def upload(
    client,
    project_id: str,
    headers: dict[str, str],
    *,
    content: bytes = PDF,
    filename: str = "invoice-2026-04.pdf",
    mime_type: str = "application/pdf",
    **kwargs,
):
    return client.post(
        f"/api/v1/projects/{project_id}/documents",
        headers=headers,
        files={"file": (filename, content, mime_type)},
        **kwargs,
    )


@pytest.fixture
def project(account, project_factory):
    return project_factory(account["headers"])


def test_documents_persist_across_app_instances(client, client_factory, account, project):
    uploaded = upload(client, project["id"], account["headers"]).json()

    with client_factory() as second_instance:
        response = second_instance.get(
            f"/api/v1/documents/{uploaded['id']}", headers=account["headers"]
        )

    assert response.status_code == 200
    assert response.json()["checksum"] == uploaded["checksum"]


def test_upload_then_read_every_document_view(client, account, project):
    headers = account["headers"]
    response = upload(client, project["id"], headers)

    assert response.status_code == 201, response.text
    document = response.json()
    assert document["status"] == "queued"
    assert document["revision"] == 1
    assert document["project_id"] == project["id"]
    assert document["filename"] == "invoice-2026-04.pdf"
    assert document["mime_type"] == "application/pdf"
    assert document["size_bytes"] == len(PDF)
    assert document["checksum"].startswith("sha256:")
    assert document["uploaded_by"] == account["user"]["id"]

    document_id = document["id"]

    status = client.get(f"/api/v1/documents/{document_id}/status", headers=headers)
    assert status.status_code == 200
    assert status.json() == {
        "status": "queued",
        "revision": 1,
        "updated_at": document["updated_at"],
    }

    content = client.get(f"/api/v1/documents/{document_id}/content", headers=headers)
    assert content.status_code == 200
    assert content.content == PDF
    assert content.headers["content-type"].startswith("application/pdf")
    assert content.headers["etag"] == f'"{document["checksum"]}"'
    assert "attachment" in content.headers["content-disposition"]

    metadata = client.get(f"/api/v1/documents/{document_id}/metadata", headers=headers)
    assert metadata.status_code == 200
    assert metadata.json()["data"]["filename"] == "invoice-2026-04.pdf"
    assert metadata.json()["data"]["page_count"] is None
    assert metadata.json()["status"] == "pending"

    validation = client.get(f"/api/v1/documents/{document_id}/validation", headers=headers)
    assert validation.status_code == 200
    results = validation.json()["results"]
    assert {item["rule"] for item in results} == {
        "file.present",
        "file.size",
        "file.mime_type",
        "file.checksum",
    }
    assert all(item["outcome"] == "pass" for item in results)

    history = client.get(f"/api/v1/documents/{document_id}/history", headers=headers)
    assert history.status_code == 200
    events = history.json()["results"]
    assert len(events) == 1
    assert events[0]["from"] is None
    assert events[0]["to"] == "queued"
    assert events[0]["reason"] == "upload_accepted"

    project_document_count = client.get(f"/api/v1/projects/{project['id']}", headers=headers)
    assert project_document_count.json()["document_count"] == 1


def test_list_filters_and_pagination(client, account, project):
    headers = account["headers"]
    first = upload(client, project["id"], headers).json()
    upload(
        client,
        project["id"],
        headers,
        content=b"invoice_number,issue_date\nINV-1,2026-11-30\n",
        filename="ledger.csv",
        mime_type="text/csv",
    )

    listing = client.get(f"/api/v1/projects/{project['id']}/documents", headers=headers)
    payload = listing.json()
    assert listing.status_code == 200
    assert payload["count"] == 2
    assert len(payload["results"]) == 2

    filtered = client.get(
        f"/api/v1/projects/{project['id']}/documents",
        params={"q": "INVOICE"},
        headers=headers,
    )
    assert filtered.json()["count"] == 1
    assert filtered.json()["results"][0]["id"] == first["id"]

    by_status = client.get(
        f"/api/v1/projects/{project['id']}/documents",
        params={"status": "valid"},
        headers=headers,
    )
    assert by_status.json()["count"] == 0

    by_mime = client.get(
        f"/api/v1/projects/{project['id']}/documents",
        params={"mime_type": "text/csv"},
        headers=headers,
    )
    assert by_mime.json()["count"] == 1
    assert by_mime.json()["results"][0]["filename"] == "ledger.csv"

    paged = client.get(
        f"/api/v1/projects/{project['id']}/documents",
        params={"page_size": 1},
        headers=headers,
    )
    assert paged.json()["count"] == 2
    assert len(paged.json()["results"]) == 1
    assert paged.json()["next"] is not None

    rejected = client.get(
        f"/api/v1/projects/{project['id']}/documents",
        params={"ordering": "unsupported"},
        headers=headers,
    )
    assert rejected.status_code == 422


def test_upload_rejections_use_stable_codes(client, account, project):
    headers = account["headers"]
    url = f"/api/v1/projects/{project['id']}/documents"

    empty = client.post(url, files={"file": ("empty.pdf", b"", "application/pdf")}, headers=headers)
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "EMPTY_FILE"

    unsupported = client.post(
        url,
        files={"file": ("setup.exe", b"MZ\x90\x00binary", "application/x-msdownload")},
        headers=headers,
    )
    assert unsupported.status_code == 415
    assert unsupported.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"

    mismatch = client.post(
        url,
        files={"file": ("fake.pdf", b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00", "application/pdf")},
        headers=headers,
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "MIME_MISMATCH"

    checksum = upload(client, project["id"], {**headers, "X-Content-SHA256": "0" * 64})
    assert checksum.status_code == 422
    assert checksum.json()["error"]["code"] == "CHECKSUM_MISMATCH"

    bad_header = upload(client, project["id"], {**headers, "X-Content-SHA256": "not-a-digest"})
    assert bad_header.status_code == 422
    assert bad_header.json()["error"]["code"] == "CHECKSUM_MISMATCH"


def test_oversize_upload_is_rejected(small_limit_client):
    small_limit_client.post(
        "/api/v1/auth/register",
        json={"email": "limits@example.com", "password": "correct-horse-9", "name": "Limits"},
    )
    token = small_limit_client.post(
        "/api/v1/auth/login",
        json={"email": "limits@example.com", "password": "correct-horse-9"},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    project = small_limit_client.post(
        "/api/v1/projects", json={"name": "Tiny Limits"}, headers=headers
    ).json()
    response = upload(
        small_limit_client,
        project["id"],
        headers,
        content=b"%PDF-" + b"0" * 40,
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_idempotency_key_replays_the_original_response(client, account, project):
    headers = {**account["headers"], "Idempotency-Key": "upload-1"}

    first = upload(client, project["id"], headers)
    second = upload(client, project["id"], headers)

    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert second.headers["idempotent-replay"] == "true"

    listing = client.get(f"/api/v1/projects/{project['id']}/documents", headers=headers)
    assert listing.json()["count"] == 1


def test_reprocess_and_delete_lifecycle(client, account, project):
    headers = account["headers"]
    document = upload(client, project["id"], headers).json()

    not_reprocessable = client.post(
        f"/api/v1/documents/{document['id']}/reprocess", headers=headers
    )
    assert not_reprocessable.status_code == 409
    assert not_reprocessable.json()["error"]["code"] == "INVALID_STATE"

    extract = client.post(f"/api/v1/documents/{document['id']}/extract", headers=headers)
    assert extract.status_code == 202
    assert extract.json()["revision"] == 1

    deleted = client.delete(f"/api/v1/documents/{document['id']}", headers=headers)
    assert deleted.status_code == 204

    hidden = client.get(f"/api/v1/documents/{document['id']}", headers=headers)
    assert hidden.status_code == 404

    listing = client.get(f"/api/v1/projects/{project['id']}/documents", headers=headers)
    assert listing.json()["count"] == 0


def test_editor_and_viewer_cannot_delete_and_non_members_cannot_read(
    client, account, project, register_user, auth_headers
):
    headers = account["headers"]
    document = upload(client, project["id"], headers).json()

    register_user(email="bob@example.com", name="Bob")
    bob = auth_headers(email="bob@example.com")

    hidden = client.get(f"/api/v1/documents/{document['id']}", headers=bob)
    assert hidden.status_code == 404

    client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"email": "bob@example.com", "role": "editor"},
        headers=headers,
    )
    editor_headers = bob

    forbidden_upload = upload(client, project["id"], editor_headers)
    assert forbidden_upload.status_code == 201  # editors may upload

    forbidden_delete = client.delete(
        f"/api/v1/documents/{document['id']}", headers=editor_headers
    )
    assert forbidden_delete.status_code == 403
    assert forbidden_delete.json()["error"]["code"] == "FORBIDDEN_ROLE"
