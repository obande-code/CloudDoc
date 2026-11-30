"""Security tests: credential storage, tokens, throttling, isolation and safe failures."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from uuid import uuid4

import fakeredis
import jwt
import pytest
from app.core.config import INSECURE_DEFAULT_SECRET_KEY, Settings
from app.core.rate_limit import (
    RedisSlidingWindowLimiter,
    ResilientLimiter,
    SlidingWindowLimiter,
)
from app.core.security import create_access_token, hash_password, verify_password
from app.main import create_app
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import text

from tests.conftest import DEFAULT_PASSWORD, TEST_DATABASE_URL

LOGIN_URL = "/api/v1/auth/login"
REGISTER_URL = "/api/v1/auth/register"
REFRESH_URL = "/api/v1/auth/refresh"
LOGOUT_URL = "/api/v1/auth/logout"
ME_URL = "/api/v1/auth/me"


def _login(client: TestClient, email: str, password: str = DEFAULT_PASSWORD):
    return client.post(LOGIN_URL, json={"email": email, "password": password})


def _register(
    client: TestClient,
    email: str = "ana@example.com",
    name: str = "Ana Lima",
    password: str = DEFAULT_PASSWORD,
):
    return client.post(REGISTER_URL, json={"email": email, "password": password, "name": name})


def _settings(client: TestClient) -> Settings:
    return client.app.state.settings


def _token_for(
    settings: Settings,
    user_id: str,
    *,
    ttl_seconds: int = 900,
    secret_key: str | None = None,
) -> str:
    token, _ = create_access_token(
        user_id=user_id,
        role="member",
        secret_key=secret_key or settings.secret_key,
        ttl_seconds=ttl_seconds,
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
    )
    return token


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# --- Password storage -------------------------------------------------------


def test_password_hashes_are_salted_and_verifiable():
    first = hash_password(DEFAULT_PASSWORD)
    second = hash_password(DEFAULT_PASSWORD)

    assert DEFAULT_PASSWORD not in first
    assert first != second, "each hash must use a fresh salt"
    assert first.startswith("pbkdf2_sha256$")
    assert verify_password(DEFAULT_PASSWORD, first) is True
    assert verify_password("wrong-password-1", first) is False
    assert verify_password(DEFAULT_PASSWORD, "not-a-hash") is False


def test_registration_persists_only_a_password_hash(client, database_engine, account):
    with database_engine.connect() as connection:
        stored = connection.execute(
            text("SELECT password_hash FROM users WHERE email = :email"),
            {"email": account["user"]["email"]},
        ).scalar_one()

    assert stored != DEFAULT_PASSWORD
    assert verify_password(DEFAULT_PASSWORD, stored) is True


# --- Token issuance and validation -----------------------------------------


def test_login_issues_a_standard_jwt_with_required_claims(client, account):
    response = _login(client, account["user"]["email"])

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == _settings(client).access_token_ttl_seconds

    header = jwt.get_unverified_header(body["access_token"])
    assert header["alg"] == "HS256"
    assert header["typ"] == "JWT"

    settings = _settings(client)
    claims = jwt.decode(
        body["access_token"],
        settings.secret_key,
        algorithms=["HS256"],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
    )
    assert claims["sub"] == account["user"]["id"]
    assert claims["role"] == "member"
    assert claims["typ"] == "access"
    assert claims["exp"] - claims["iat"] == settings.access_token_ttl_seconds
    assert claims["jti"]


def test_token_signed_with_a_foreign_secret_is_rejected(client, account):
    settings = _settings(client)
    forged = _token_for(settings, account["user"]["id"], secret_key="x" * 48)

    response = client.get(ME_URL, headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_INVALID"


def test_expired_token_is_rejected(client, account):
    settings = _settings(client)
    expired = _token_for(settings, account["user"]["id"], ttl_seconds=-5)

    response = client.get(ME_URL, headers={"Authorization": f"Bearer {expired}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_tampered_token_is_rejected(client, account):
    settings = _settings(client)
    token = _token_for(settings, account["user"]["id"])
    head, payload, signature = token.split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]

    response = client.get(
        ME_URL, headers={"Authorization": f"Bearer {head}.{payload}.{flipped}"}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_INVALID"


def test_unsigned_token_is_rejected(client, account):
    settings = _settings(client)
    issued_at = int(time.time())
    header = _b64(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = _b64(
        json.dumps(
            {
                "sub": account["user"]["id"],
                "role": "admin",
                "typ": "access",
                "iss": settings.jwt_issuer,
                "aud": settings.jwt_audience,
                "iat": issued_at,
                "exp": issued_at + 900,
                "jti": "forged",
            }
        ).encode()
    )

    response = client.get(ME_URL, headers={"Authorization": f"Bearer {header}.{payload}."})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_INVALID"


def test_token_for_an_unknown_user_is_rejected(client):
    settings = _settings(client)
    token = _token_for(settings, str(uuid4()))

    response = client.get(ME_URL, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_INVALID"


@pytest.mark.parametrize(
    "path",
    ["/api/v1/projects", ME_URL, "/api/v1/documents/00000000-0000-0000-0000-000000000000"],
)
def test_protected_endpoints_require_a_bearer_token(client, path):
    response = client.get(path)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_401_uses_the_error_envelope_and_advertises_bearer(client):
    response = client.get("/api/v1/projects")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    error = response.json()["error"]
    assert error["code"] == "NOT_AUTHENTICATED"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert "Traceback" not in response.text


# --- Login behaviour --------------------------------------------------------


def test_login_failures_do_not_reveal_whether_an_account_exists(client, account):
    wrong_password = _login(client, account["user"]["email"], "wrong-password-1")
    unknown_email = _login(client, "nobody@example.com", "wrong-password-1")

    assert wrong_password.status_code == unknown_email.status_code == 401
    wrong_error = wrong_password.json()["error"]
    unknown_error = unknown_email.json()["error"]
    assert wrong_error["code"] == unknown_error["code"] == "INVALID_CREDENTIALS"
    assert wrong_error["message"] == unknown_error["message"]


def test_inactive_account_cannot_log_in_or_use_an_existing_token(client, account, database_engine):
    token = _token_for(_settings(client), account["user"]["id"])
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE users SET is_active = false WHERE email = :email"),
            {"email": account["user"]["email"]},
        )

    login = _login(client, account["user"]["email"])
    me = client.get(ME_URL, headers={"Authorization": f"Bearer {token}"})

    assert login.status_code == 401
    assert login.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "TOKEN_INVALID"


def test_validation_failures_do_not_echo_credentials(client):
    response = client.post(
        REGISTER_URL,
        json={"email": "not-an-email", "password": "s3cret-value-123", "name": "Ana"},
    )

    assert response.status_code == 422
    assert "s3cret-value-123" not in response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


# --- Rate limiting ----------------------------------------------------------


def test_failed_logins_are_throttled_for_the_client(client_factory):
    with client_factory(rate_limit_enabled=True, login_max_failures=3) as client:
        assert _register(client).status_code == 201
        for _ in range(3):
            assert _login(client, "ana@example.com", "wrong-password-1").status_code == 401

        blocked = _login(client, "ana@example.com", "wrong-password-1")

        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.json()["error"]["request_id"] == blocked.headers["X-Request-ID"]
        # A correct password is also refused while the window is hot, so the limit cannot be probed.
        assert _login(client, "ana@example.com").status_code == 429


def test_successful_login_resets_the_failure_budget(client_factory):
    with client_factory(rate_limit_enabled=True, login_max_failures=3) as client:
        assert _register(client).status_code == 201
        for _ in range(2):
            assert _login(client, "ana@example.com", "wrong-password-1").status_code == 401

        assert _login(client, "ana@example.com").status_code == 200

        for _ in range(2):
            assert _login(client, "ana@example.com", "wrong-password-1").status_code == 401
        assert _login(client, "ana@example.com").status_code == 200


def test_registration_is_throttled_per_client(client_factory):
    with client_factory(rate_limit_enabled=True, login_max_failures=2) as client:
        assert _register(client, email="one@example.com").status_code == 201
        assert _register(client, email="two@example.com").status_code == 201

        blocked = _register(client, email="three@example.com")

        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"


def test_general_rate_limit_rejects_a_burst(client_factory):
    with client_factory(
        rate_limit_enabled=True,
        rate_limit_requests=3,
        rate_limit_window_seconds=60,
    ) as client:
        for _ in range(3):
            assert client.get("/").status_code == 200

        blocked = client.get("/")

        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"
        assert int(blocked.headers["Retry-After"]) >= 1


def test_health_probes_are_exempt_from_rate_limits(client_factory):
    with client_factory(
        rate_limit_enabled=True,
        rate_limit_requests=1,
        rate_limit_window_seconds=60,
    ) as client:
        for _ in range(5):
            assert client.get("/healthz").status_code == 200


# --- Refresh tokens and revocation -----------------------------------------


def _login_pair(client: TestClient, email: str = "ana@example.com") -> dict:
    response = _login(client, email)
    assert response.status_code == 200, response.text
    return response.json()


def _refresh(client: TestClient, token: str):
    return client.post(REFRESH_URL, json={"refresh_token": token})


def test_login_returns_an_opaque_refresh_token_stored_only_as_a_hash(
    client, account, database_engine
):
    pair = _login_pair(client, account["user"]["email"])
    refresh = pair["refresh_token"]

    assert pair["refresh_expires_in"] == _settings(client).refresh_token_ttl_seconds
    assert refresh.count(".") != 2, "refresh tokens must not be JWTs"

    digest = hashlib.sha256(refresh.encode("utf-8")).hexdigest()
    with database_engine.connect() as connection:
        stored = connection.execute(text("SELECT token_hash FROM refresh_tokens")).scalars().all()

    assert digest in stored
    assert refresh not in stored


def test_refresh_rotates_the_token_and_reuse_revokes_the_family(client, account):
    first = _login_pair(client, account["user"]["email"])

    rotated = _refresh(client, first["refresh_token"])
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert (
        client.get(
            ME_URL, headers={"Authorization": f"Bearer {second['access_token']}"}
        ).status_code
        == 200
    )

    reused = _refresh(client, first["refresh_token"])
    assert reused.status_code == 401
    assert reused.json()["error"]["code"] == "TOKEN_REVOKED"

    # The theft response also kills the replacement the legitimate client holds.
    after = _refresh(client, second["refresh_token"])
    assert after.status_code == 401
    assert after.json()["error"]["code"] == "TOKEN_REVOKED"


def test_refresh_rejects_unknown_and_expired_tokens(client, account, database_engine):
    unknown = _refresh(client, "unknown-refresh-token-value")
    assert unknown.status_code == 401
    assert unknown.json()["error"]["code"] == "TOKEN_INVALID"

    pair = _login_pair(client, account["user"]["email"])
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE refresh_tokens SET expires_at = now() - interval '1 minute'")
        )

    expired = _refresh(client, pair["refresh_token"])
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_logout_revokes_the_access_token_and_refresh_family(client, account):
    pair = _login_pair(client, account["user"]["email"])
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    assert client.get(ME_URL, headers=headers).status_code == 200

    logged_out = client.post(
        LOGOUT_URL, json={"refresh_token": pair["refresh_token"]}, headers=headers
    )
    assert logged_out.status_code == 204

    me = client.get(ME_URL, headers=headers)
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "TOKEN_REVOKED"

    rotate = _refresh(client, pair["refresh_token"])
    assert rotate.status_code == 401
    assert rotate.json()["error"]["code"] == "TOKEN_REVOKED"


def test_logout_without_a_body_still_revokes_the_access_token(client, account):
    pair = _login_pair(client, account["user"]["email"])
    headers = {"Authorization": f"Bearer {pair['access_token']}"}

    assert client.post(LOGOUT_URL, headers=headers).status_code == 204
    assert client.get(ME_URL, headers=headers).json()["error"]["code"] == "TOKEN_REVOKED"


# --- Shared Redis rate limiting --------------------------------------------


def test_redis_limiter_shares_one_window_across_instances():
    server = fakeredis.FakeServer()
    first = RedisSlidingWindowLimiter(
        fakeredis.FakeRedis(server=server, decode_responses=True),
        limit=2,
        window_seconds=60,
        prefix="test",
    )
    second = RedisSlidingWindowLimiter(
        fakeredis.FakeRedis(server=server, decode_responses=True),
        limit=2,
        window_seconds=60,
        prefix="test",
    )

    assert first.hit("ip") is None
    assert second.hit("ip") is None
    assert first.hit("ip") is not None
    assert first.hit("other-ip") is None

    first.reset("ip")
    assert second.hit("ip") is None


def test_redis_limiter_reports_retry_after_from_the_oldest_event():
    now = [1000.0]
    limiter = RedisSlidingWindowLimiter(
        fakeredis.FakeRedis(decode_responses=True),
        limit=2,
        window_seconds=60,
        prefix="test",
        clock=lambda: now[0],
    )
    limiter.record("ip")
    limiter.record("ip")

    assert limiter.retry_after("ip") == 60
    now[0] += 30
    assert limiter.retry_after("ip") == 30


def test_limiter_falls_back_to_memory_when_redis_fails():
    class BrokenRedis:
        def pipeline(self, transaction: bool = True):
            raise RedisError("redis is down")

    limiter = ResilientLimiter(
        RedisSlidingWindowLimiter(BrokenRedis(), limit=2, window_seconds=60),  # type: ignore[arg-type]
        SlidingWindowLimiter(limit=2, window_seconds=60),
    )

    assert limiter.hit("ip") is None
    assert limiter.hit("ip") is None
    assert limiter.hit("ip") is not None


# --- Authorization isolation ------------------------------------------------


def _uploads(client: TestClient, headers: dict[str, str], project_id: str):
    return client.post(
        f"/api/v1/projects/{project_id}/documents",
        files={"file": ("invoice.pdf", b"%PDF-1.7\n", "application/pdf")},
        headers=headers,
    )


def test_non_members_cannot_reach_a_project_or_its_documents(
    client, account, project_factory, register_user, auth_headers
):
    project = project_factory(account["headers"])
    document = _uploads(client, account["headers"], project["id"])
    assert document.status_code == 201
    document_id = document.json()["id"]

    register_user(email="eve@example.com", name="Eve Outsider")
    eve = auth_headers(email="eve@example.com")

    project_reads = [
        client.get(f"/api/v1/projects/{project['id']}", headers=eve),
        client.patch(
            f"/api/v1/projects/{project['id']}", json={"name": "Hijacked"}, headers=eve
        ),
        client.request(
            "DELETE",
            f"/api/v1/projects/{project['id']}",
            json={"confirm": project["name"]},
            headers=eve,
        ),
        client.get(f"/api/v1/projects/{project['id']}/members", headers=eve),
        client.get(f"/api/v1/projects/{project['id']}/documents", headers=eve),
        _uploads(client, eve, project["id"]),
    ]
    document_reads = [
        client.get(f"/api/v1/documents/{document_id}", headers=eve),
        client.get(f"/api/v1/documents/{document_id}/status", headers=eve),
        client.get(f"/api/v1/documents/{document_id}/content", headers=eve),
        client.get(f"/api/v1/documents/{document_id}/metadata", headers=eve),
        client.get(f"/api/v1/documents/{document_id}/validation", headers=eve),
        client.get(f"/api/v1/documents/{document_id}/history", headers=eve),
        client.post(f"/api/v1/documents/{document_id}/reprocess", headers=eve),
        client.delete(f"/api/v1/documents/{document_id}", headers=eve),
    ]

    for response in [*project_reads, *document_reads]:
        # 404 rather than 403: non-members must not learn that the resource exists.
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "NOT_FOUND"

    listing = client.get("/api/v1/projects", headers=eve)
    assert listing.status_code == 200
    assert listing.json()["count"] == 0


def test_viewer_can_read_but_not_write_documents(
    client, account, project_factory, register_user, auth_headers
):
    project = project_factory(account["headers"])
    document = _uploads(client, account["headers"], project["id"])
    assert document.status_code == 201
    document_id = document.json()["id"]

    register_user(email="bob@example.com", name="Bob Viewer")
    bob = auth_headers(email="bob@example.com")
    added = client.post(
        f"/api/v1/projects/{project['id']}/members",
        json={"email": "bob@example.com", "role": "viewer"},
        headers=account["headers"],
    )
    assert added.status_code == 201

    assert client.get(f"/api/v1/documents/{document_id}", headers=bob).status_code == 200
    assert client.get(f"/api/v1/documents/{document_id}/content", headers=bob).status_code == 200

    for response in [
        _uploads(client, bob, project["id"]),
        client.post(f"/api/v1/documents/{document_id}/reprocess", headers=bob),
        client.delete(f"/api/v1/documents/{document_id}", headers=bob),
    ]:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN_ROLE"


# --- Secret management and safe failure -------------------------------------


def test_production_refuses_a_default_or_short_secret():
    with pytest.raises(ValidationError):
        Settings(environment="production", secret_key=INSECURE_DEFAULT_SECRET_KEY)
    with pytest.raises(ValidationError):
        Settings(environment="production", secret_key="short-secret")

    settings = Settings(environment="production", secret_key="x" * 48)
    assert settings.is_production is True


def test_production_refuses_debug_mode():
    with pytest.raises(ValidationError):
        Settings(environment="production", secret_key="x" * 48, debug=True)


def test_unexpected_errors_are_generic(monkeypatch, clean_database):
    def explode(*args, **kwargs):
        raise RuntimeError("sensitive-internal-detail")

    monkeypatch.setattr("app.api.v1.endpoints.auth.authenticate_user", explode)
    settings = Settings(
        environment="test",
        secret_key="test-secret-key-0123456789abcdef",
        database_url=TEST_DATABASE_URL,
        rate_limit_enabled=False,
    )

    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        response = client.post(
            LOGIN_URL, json={"email": "ana@example.com", "password": DEFAULT_PASSWORD}
        )

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "INTERNAL_ERROR"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert "sensitive-internal-detail" not in response.text
    assert "Traceback" not in response.text
