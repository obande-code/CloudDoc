"""Application factory.

``create_app`` is the single place that wires infrastructure, versioned routers and the generated
Swagger UI, so tests can build isolated applications with their own settings and database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.endpoints.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.middleware import RequestIDMiddleware
from app.core.rate_limit import RateLimitMiddleware, build_limiter
from app.db.session import build_engine, build_session_factory
from app.storage.s3 import S3Storage

API_DESCRIPTION = """
CloudDoc stores documents inside projects, validates their structure on ingest, and exposes a
machine-readable processing status with a complete transition history.

### Authentication
Send `Authorization: Bearer <access_token>` on every endpoint except registration, login and the
operations probes. Obtain a token from `POST /api/v1/auth/login`. Access tokens are HS256-signed
JWTs with a 15-minute default lifetime; the user and their project membership are re-checked on
every request, so a token never grants access by itself.

### Rate limits
General traffic is limited per client IP (600 requests/minute by default), and failed logins are
limited per client IP and email address (20 per 5 minutes). A throttled request returns `429` with
the standard error envelope and a `Retry-After` header. Health probes are exempt.

### Versioning
All resources live under `/api/v1`. Within a major version only additive changes are made; a
breaking change ships as `/api/v2` with a deprecation window.

### Errors
Every failure uses one envelope:

```json
{"error": {"code": "FILE_TOO_LARGE", "message": "...", "request_id": "req_...", "details": {}}}
```

`code` is stable and machine-readable; `request_id` matches the `X-Request-ID` response header and
the server logs. Validation failures add an `errors` array with one entry per field.

### Pagination
List endpoints return `{count, next, previous, results}` and accept `page` and `page_size`
(default 25, maximum 100).
"""

TAGS_METADATA = [
    {
        "name": "Authentication",
        "description": "Register, log in, and read the current user.",
    },
    {
        "name": "Projects",
        "description": "Projects, membership and per-project document scope.",
    },
    {
        "name": "Documents",
        "description": (
            "Upload, list, download, validate and track documents. Status changes are recorded "
            "as immutable history events."
        ),
    },
    {
        "name": "Operations",
        "description": "Liveness and readiness probes for orchestrators.",
    },
]


def create_app(settings: Settings | None = None) -> FastAPI:
    active_settings = settings or get_settings()
    docs_enabled = active_settings.swagger_enabled

    engine = build_engine(active_settings)
    session_factory = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        for limiter in (app.state.request_limiter, app.state.auth_limiter):
            close = getattr(limiter, "close", None)
            if callable(close):
                close()
        if app.state.storage is not None:
            app.state.storage.close()
        app.state.engine.dispose()

    app = FastAPI(
        title=active_settings.app_name,
        version=active_settings.app_version,
        summary="Document storage, validation, processing and status tracking.",
        description=API_DESCRIPTION,
        openapi_url="/api/schema" if docs_enabled else None,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        swagger_ui_parameters={
            "persistAuthorization": True,
            "displayRequestDuration": True,
            "filter": True,
        },
        openapi_tags=TAGS_METADATA,
        contact={
            "name": "CloudDoc maintainers",
            "url": "https://github.com/obande-code/CloudDoc",
        },
        license_info={"name": "Proprietary"},
        servers=[
            {"url": "http://127.0.0.1:8000", "description": "Local development"},
            {"url": "https://api.clouddoc.example.com", "description": "Production (planned)"},
        ],
        debug=active_settings.debug,
        lifespan=lifespan,
    )

    app.state.settings = active_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.storage = S3Storage.from_settings(active_settings)
    app.state.request_limiter = build_limiter(
        active_settings,
        limit=active_settings.rate_limit_requests,
        window_seconds=active_settings.rate_limit_window_seconds,
        namespace="requests",
    )
    app.state.auth_limiter = build_limiter(
        active_settings,
        limit=active_settings.login_max_failures,
        window_seconds=active_settings.login_failure_window_seconds,
        namespace="auth",
    )

    # The last middleware added is the outermost one. RequestID must wrap the limiter so a 429
    # still carries a request ID that matches the logs.
    app.add_middleware(
        RateLimitMiddleware,
        settings=active_settings,
        limiter=app.state.request_limiter,
    )
    if active_settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(active_settings.cors_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID", "Idempotent-Replay", "ETag", "Retry-After"],
        )
    app.add_middleware(RequestIDMiddleware)

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(api_router, prefix=active_settings.api_v1_prefix)

    @app.get("/", include_in_schema=False)
    def index() -> dict[str, str]:
        return {
            "name": active_settings.app_name,
            "version": active_settings.app_version,
            "docs": "/docs",
            "openapi": "/api/schema",
            "health": "/healthz",
        }

    return app


app = create_app()
