from __future__ import annotations


def test_health_endpoints(client):
    liveness = client.get("/healthz")
    assert liveness.status_code == 200
    assert liveness.json()["status"] == "ok"

    readiness = client.get("/readyz")
    assert readiness.status_code == 200
    assert readiness.json()["checks"]["database"]["ok"] is True


def test_openapi_schema_documents_versioned_resources(client):
    response = client.get("/api/schema")

    assert response.status_code == 200
    document = response.json()
    assert document["openapi"].startswith("3.1")
    paths = document["paths"]
    assert "/api/v1/auth/login" in paths
    assert "/api/v1/projects" in paths
    assert "/api/v1/projects/{project_id}/documents" in paths
    assert "/api/v1/documents/{document_id}/status" in paths
    assert "/api/v1/documents/{document_id}/content" in paths
    assert "/api/v1/documents/{document_id}/history" in paths
    assert "ErrorEnvelope" in document["components"]["schemas"]
    assert "BearerAuth" in document["components"]["securitySchemes"]


def test_swagger_ui_is_served(client):
    response = client.get("/docs")

    assert response.status_code == 200
    assert "swagger" in response.text.lower()
