from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
import pytest
from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

DEFAULT_PASSWORD = "correct-horse-9"
TEST_DATABASE_URL = os.environ.get(
    "CLOUDDOC_TEST_DATABASE_URL",
    "postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc_test",
)
_TABLES = (
    "document_metadata, validation_results, status_events, documents, "
    "memberships, idempotency_keys, access_token_revocations, refresh_tokens, projects, users"
)


@pytest.fixture(scope="session")
def database_engine() -> Iterator[Engine]:
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_database(database_engine: Engine) -> Iterator[None]:
    with database_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {_TABLES} RESTART IDENTITY CASCADE"))
    yield


def _client(**overrides: Any) -> TestClient:
    defaults: dict[str, Any] = {
        "environment": "test",
        "secret_key": "test-secret-key-0123456789abcdef",
        "database_url": TEST_DATABASE_URL,
        # Individual tests opt in with an explicit limit they can trip deliberately.
        "rate_limit_enabled": False,
    }
    defaults.update(overrides)
    return TestClient(create_app(Settings(**defaults)))


@pytest.fixture
def client(clean_database: None) -> Iterator[TestClient]:
    with _client() as test_client:
        yield test_client


@pytest.fixture
def client_factory(clean_database: None):
    def _make(**overrides: Any) -> TestClient:
        return _client(**overrides)

    return _make


@pytest.fixture
def small_limit_client(clean_database: None) -> Iterator[TestClient]:
    """An app whose upload cap is 32 bytes, to exercise the size guard cheaply."""

    with _client(max_upload_bytes=32) as test_client:
        yield test_client


@pytest.fixture
def register_user(client: TestClient):
    def _register(
        email: str = "ana@example.com",
        name: str = "Ana Lima",
        password: str = DEFAULT_PASSWORD,
    ) -> dict[str, Any]:
        response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "name": name},
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _register


@pytest.fixture
def auth_headers(client: TestClient):
    def _headers(
        email: str = "ana@example.com", password: str = DEFAULT_PASSWORD
    ) -> dict[str, str]:
        response = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _headers


@pytest.fixture
def account(register_user, auth_headers) -> dict[str, Any]:
    return {"user": register_user(), "headers": auth_headers()}


@pytest.fixture
def project_factory(client: TestClient):
    def _create(
        headers: dict[str, str],
        name: str = "Q4 Vendor Invoices",
        **extra: Any,
    ) -> dict[str, Any]:
        response = client.post(
            "/api/v1/projects",
            json={"name": name, **extra},
            headers=headers,
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _create
