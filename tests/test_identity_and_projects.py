from __future__ import annotations

from tests.conftest import DEFAULT_PASSWORD


def test_missing_token_returns_error_envelope(client):
    response = client.get("/api/v1/projects")

    assert response.status_code == 401
    error = response.json()["error"]
    assert error["code"] == "NOT_AUTHENTICATED"
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_request_id_is_echoed(client):
    response = client.get("/healthz", headers={"X-Request-ID": "req_test-123"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req_test-123"


def test_register_login_and_read_me(client, account):
    assert account["user"]["email"] == "ana@example.com"
    assert account["user"]["role"] == "member"

    response = client.get("/api/v1/auth/me", headers=account["headers"])

    assert response.status_code == 200
    assert response.json()["id"] == account["user"]["id"]


def test_duplicate_email_conflict(client, account):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "ANA@example.com",
            "password": DEFAULT_PASSWORD,
            "name": "Ana Again",
        },
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_TAKEN"


def test_weak_password_is_rejected(client):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "weak@example.com", "password": "short1", "name": "Weak"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "PASSWORD_TOO_WEAK"


def test_validation_errors_are_listed_per_field(client):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "not-an-email", "password": "", "name": ""},
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert {"email", "password", "name"} <= {item["field"] for item in error["errors"]}


def test_project_lifecycle(client, account, project_factory):
    headers = account["headers"]
    project = project_factory(
        headers, validation={"required_fields": ["invoice_number", "issue_date"]}
    )

    assert project["role"] == "owner"
    assert project["member_count"] == 1
    assert project["document_count"] == 0
    assert project["validation"] == {"required_fields": ["invoice_number", "issue_date"]}

    listing = client.get("/api/v1/projects", headers=headers)
    payload = listing.json()
    assert listing.status_code == 200
    assert payload["count"] == 1
    assert payload["next"] is None
    assert payload["previous"] is None
    assert payload["results"][0]["id"] == project["id"]

    renamed = client.patch(
        f"/api/v1/projects/{project['id']}",
        json={"name": "Renamed Project"},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed Project"

    members = client.get(f"/api/v1/projects/{project['id']}/members", headers=headers)
    assert members.status_code == 200
    assert [member["user_id"] for member in members.json()] == [account["user"]["id"]]


def test_duplicate_project_name_conflicts(client, account, project_factory):
    project_factory(account["headers"], name="Q4 Vendor Invoices")

    response = client.post(
        "/api/v1/projects",
        json={"name": "q4 vendor invoices"},
        headers=account["headers"],
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DUPLICATE_PROJECT"

    listing = client.get("/api/v1/projects", headers=account["headers"])
    assert listing.json()["count"] == 1


def test_non_member_gets_404_and_viewer_is_read_only(
    client, account, project_factory, register_user, auth_headers
):
    headers = account["headers"]
    project = project_factory(headers)
    register_user(email="bob@example.com", name="Bob Viewer")
    bob = auth_headers(email="bob@example.com")

    hidden = client.get(f"/api/v1/projects/{project['id']}", headers=bob)
    assert hidden.status_code == 404
    assert hidden.json()["error"]["code"] == "NOT_FOUND"

    added = client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"email": "bob@example.com", "role": "viewer"},
        headers=headers,
    )
    assert added.status_code == 201
    assert added.json()["role"] == "viewer"

    visible = client.get(f"/api/v1/projects/{project['id']}", headers=bob)
    assert visible.status_code == 200
    assert visible.json()["role"] == "viewer"

    forbidden = client.patch(
        f"/api/v1/projects/{project['id']}",
        json={"name": "Hijacked"},
        headers=bob,
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_last_owner_cannot_be_demoted(client, account, project_factory):
    headers = account["headers"]
    project = project_factory(headers)

    response = client.patch(
        f"/api/v1/projects/{project['id']}/members/{account['user']['id']}",
        json={"role": "viewer"},
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LAST_OWNER"


def test_archive_requires_confirmation_and_blocks_upload(client, account, project_factory):
    headers = account["headers"]
    project = project_factory(headers)
    url = f"/api/v1/projects/{project['id']}"

    wrong = client.request("DELETE", url, json={"confirm": "not the name"}, headers=headers)
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "CONFIRMATION_MISMATCH"

    archived = client.request("DELETE", url, json={"confirm": project["name"]}, headers=headers)
    assert archived.status_code == 204

    upload = client.post(
        f"{url}/documents",
        files={"file": ("invoice.pdf", b"%PDF-1.7\n", "application/pdf")},
        headers=headers,
    )
    assert upload.status_code == 409
    assert upload.json()["error"]["code"] == "PROJECT_ARCHIVED"
