# CloudDoc

Cloud-native document management and processing API.

CloudDoc gives a team one authoritative place to store documents, validate them, extract their
metadata, and answer the question *"is this document processed, and did it pass?"* without asking
a person. It is an API-first platform built with FastAPI on Python 3.11+ and PostgreSQL 16, with
S3-compatible object storage for direct uploads and asynchronous processing on the roadmap.

> **Status: PostgreSQL-backed API implemented.** Product requirements, user stories, API
> specification, architecture and delivery tracker are complete, and the FastAPI application
> exposes versioned project and document endpoints with validation, consistent errors and Swagger
> documentation, JWT authentication with refresh rotation, and Redis-backed rate limiting.
> Persistence runs on PostgreSQL through SQLAlchemy models, repositories and Alembic migrations,
> documents upload directly to a private S3-compatible bucket through short-lived presigned URLs,
> and the whole stack starts with `docker compose up --build`. Processing tasks and metadata
> extraction are still to come. See the [roadmap](#roadmap).

---

## Table of contents

- [What it does](#what-it-does)
- [Documentation](#documentation)
- [Quickstart](#quickstart)
- [Architecture at a glance](#architecture-at-a-glance)
- [Repository layout](#repository-layout)
- [Roadmap](#roadmap)
- [Contributing](#contributing)

## What it does

| Capability | Summary |
|---|---|
| **Projects** | Documents live in projects; access is scoped by membership with `owner` / `editor` / `viewer` roles |
| **Secure ingest** | Uploads are size- and type-checked, magic-byte sniffed, and SHA-256 verified |
| **Validation** | Structural checks run on ingest; projects can require specific metadata fields |
| **Metadata extraction** | Async extraction of page count, title/author, column headers and more |
| **Processing pipeline** | Idempotent, retryable worker jobs with bounded backoff and per-job timeouts |
| **Status tracking** | Eight fixed lifecycle states, an immutable transition history, and a cheap status endpoint for polling |
| **Audit trail** | Every transition records actor, reason code, revision and timestamp |

## Documentation

| Document | What it answers |
|---|---|
| [Product requirements](docs/product-requirements.md) | What we are building, for whom, and what is out of scope |
| [User stories](docs/user-stories.md) | Every feature as a testable story with acceptance criteria |
| [API capabilities](docs/api-capabilities.md) | Endpoints, auth, errors, pagination, lifecycle, authorization matrix |
| [Database](docs/database.md) | Tables, relationships, indexes, migrations and transaction boundaries |
| [Security](docs/security.md) | Threat model, credential and token handling, rate limits, secret management |
| [Architecture](docs/architecture.md) | Diagrams, data model, flows, security, ADRs, testing strategy |
| [Contributing](CONTRIBUTING.md) | Branching model, commit conventions, review and release process |
| [Task tracker](TASKS.md) | Live delivery plan and status |

## Quickstart

### One command (Docker Compose)

Requires Docker Engine or Docker Desktop with Compose v2. No local Python, PostgreSQL, or Redis is
needed.

```bash
docker compose up --build
```

This builds the API image and starts `db` (PostgreSQL 16), `redis`, `minio` (S3-compatible object
storage, with `minio-init` creating the private `clouddoc` bucket), a one-shot `migrate` service
that runs `alembic upgrade head`, the `api`, a Celery `worker`, and a `beat` scheduler for periodic
tasks. Database, Redis and object data
use named volumes, so `docker compose down` keeps data and `docker compose down -v` resets it.

The `minio` service runs [Silo](https://github.com/pgsty/silo), a maintained AGPL fork of the MinIO
server pinned by release tag: it speaks the same S3 API, reads the same `MINIO_*` variables, and
serves the console on the same `9001` port. MinIO's own community images are no longer published
(removed from Docker Hub, and quay.io rejects anonymous pulls), so the fork keeps one-command
startup working without a registry login.

- Swagger UI: <http://localhost:8000/docs>
- Readiness (used by the container health check): <http://localhost:8000/readyz>
- MinIO console: <http://localhost:9001> (`clouddoc` / `clouddoc-secret` by default)
- Follow logs: `docker compose logs -f api worker beat`
- Stop: `docker compose down` (add `-v` to delete database, Redis and object data)

Copy [`.env.example`](.env.example) to `.env` to override the development secret, the published
port (`API_PORT`), or the database credentials (`POSTGRES_*`). Compose builds the internal `db`
and `redis` URLs itself; the `CLOUDDOC_DATABASE_URL` value in `.env.example` is only for running
the API directly on the host.

### Direct uploads (object storage)

Large files never pass through the API process. Three calls move a document into the private
bucket, and the API keeps the metadata, checksum and status history in PostgreSQL:

```bash
# 1. Reserve a document and receive a short-lived presigned POST policy
curl -s -X POST http://localhost:8000/api/v1/projects/$PROJECT_ID/documents/uploads \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"filename":"invoice.pdf","mime_type":"application/pdf","size_bytes":48213}'

# 2. POST every field from `fields` as form data, then the file part
curl -X POST "$UPLOAD_URL" \
  -F "key=$KEY" -F "Content-Type=application/pdf" -F "policy=$POLICY" \
  -F "x-amz-algorithm=$ALGORITHM" -F "x-amz-credential=$CREDENTIAL" \
  -F "x-amz-date=$DATE" -F "x-amz-signature=$SIGNATURE" \
  -F "file=@invoice.pdf;type=application/pdf"

# 3. Confirm: the API verifies the object, records its SHA-256 and queues it
curl -s -X POST http://localhost:8000/api/v1/documents/$DOCUMENT_ID/upload/complete \
  -H "Authorization: Bearer $TOKEN"
```

The `fields` object is provider-specific: send all of it, unchanged, before the file part.

`GET /api/v1/documents/{id}/download-url` returns a five-minute presigned GET. `/content` keeps
streaming database-backed documents and returns `409 OBJECT_NOT_STORED` for object-backed ones,
because redirecting an authenticated request would forward the `Authorization` header to
storage, which S3 rejects. Cost and abuse are bounded at every step: the bucket has no anonymous access and
the API uses a dedicated identity limited to object read/write/delete in that bucket, the upload
policy pins one key, the media type and an exact byte-length range (so storage refuses a bigger or
smaller file), tickets expire, rejected objects are deleted immediately, each project has a hard
`CLOUDDOC_S3_MAX_PROJECT_BYTES` quota, and each account has a `CLOUDDOC_S3_MAX_USER_BYTES`
ceiling that spans every project it uploaded into. A scheduled sweep
(`clouddoc.purge_expired_uploads`, every 15 minutes by default) deletes objects whose ticket
expired unconfirmed and archives the document row. Multipart
`POST /projects/{id}/documents` ingest still works and keeps its bytes in PostgreSQL.

### Local Python environment

Dependencies live in a virtual environment outside the repository and outside iCloud. Create it
once, then use the same `UV_PROJECT_ENVIRONMENT` for every command:

```bash
export UV_PROJECT_ENVIRONMENT="$HOME/.venvs/clouddoc"
uv sync --extra dev
```

PostgreSQL 16 must be running. Create the role and databases once (skip anything that already
exists), apply migrations, then start the server:

```bash
psql -d postgres -c "CREATE ROLE clouddoc LOGIN PASSWORD 'clouddoc';"
createdb -O clouddoc clouddoc
createdb -O clouddoc clouddoc_test
export CLOUDDOC_DATABASE_URL="postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc"
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

- Swagger UI: <http://127.0.0.1:8000/docs>
- OpenAPI document: <http://127.0.0.1:8000/api/schema>
- Liveness / readiness: `/healthz`, `/readyz`

Run the checks:

```bash
uv run pytest
uv run ruff check app tests migrations
uv run alembic check
```

Configuration is read from `CLOUDDOC_*` environment variables or a local `.env`; copy
[`.env.example`](.env.example) to start. Swagger and the OpenAPI route are disabled in production
unless `CLOUDDOC_DOCS_ENABLED=true`.

## Architecture at a glance

```mermaid
graph LR
    C[API clients] --> LB[Load balancer / TLS]
    LB --> API[FastAPI service<br/>stateless × N]
    API --> PG[(PostgreSQL<br/>metadata · status · audit)]
    API --> S3[(Object storage<br/>document binaries)]
    API -- enqueue --> RD[(Redis)]
    RD -- consume --> W[Celery workers<br/>extract · validate]
    W --> PG
    W --> S3
```

Full component, sequence, ER and deployment diagrams are in
[`docs/architecture.md`](docs/architecture.md).

### Lifecycle

```
uploaded → validating → queued → processing → valid | invalid | failed
                                                  ↑        │
                                                  └─ queued (reprocess)
any terminal → archived
```

## Repository layout

```
CloudDoc/
├── app/
│   ├── main.py                # app factory, middleware, Swagger/OpenAPI
│   ├── worker.py              # Celery application; async task entry point
│   ├── core/                  # settings, errors, tokens, rate limits, request IDs
│   ├── api/v1/                # HTTP layer: routers, endpoints, auth dependencies
│   ├── schemas/               # request/response models at the HTTP boundary
│   ├── services/              # business rules; no HTTP or SQL
│   ├── repositories/          # SQLAlchemy queries; flush only, never commit
│   ├── db/                    # engine, session factory, ORM models and constraints
│   ├── storage/               # S3-compatible adapter: presign, head, bounded read, delete
│   └── domain/                # document lifecycle state machine
├── migrations/                # Alembic revisions
├── alembic.ini
├── tests/                     # API contract, persistence and authorization tests
├── docs/                      # requirements, stories, API spec, database, security
├── docker-compose.yml         # API + worker + PostgreSQL + Redis + MinIO + migrations
├── Dockerfile                 # multi-stage, non-root API image
├── .dockerignore
├── pyproject.toml             # dependencies, pytest and ruff config
├── .env.example
└── TASKS.md
```

Request flow is strictly one direction: `api` → `services` → `repositories` → `db`. Services never
build SQL or HTTP responses, repositories never commit, and `app/api/deps.py::get_session` is the
single transaction boundary.

## Roadmap

| Milestone | Scope | State |
|---|---|---|
| **M0 — Foundation** | Repo, conventions, CI, Compose stack, health checks | 🟢 Compose stack, migrations, volumes, health checks and CI (lint, tests, drift) done; mypy/schema diff pending |
| **M1 — Identity** | Register, login, refresh/revoke, roles | 🟢 Register/login/refresh/revoke, roles and throttling implemented |
| **M2 — Projects** | Projects and membership with isolation tests | 🟡 CRUD, membership, archival persisted in PostgreSQL |
| **M3 — Documents** | Upload, validation, list, download, soft delete | 🟢 Presigned direct uploads to a private bucket, multipart ingest, verified download and delete |
| **M4 — Processing** | Async extraction, retries, reprocess, full history | 🟡 Status/history API and Celery worker container; processing tasks pending |
| **M5 — Hardening** | Metrics, load test, docs polish, v0.1.0 tag | ⬜ Not started |

## Contributing

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) before your first pull request. In short:

1. Branch from `main` as `feat/<task-id>-<slug>`, `fix/…`, `docs/…`, `chore/…`.
2. Commit with [Conventional Commits](https://www.conventionalcommits.org/) and reference the task ID.
3. Keep PRs small, focused, and green on CI.
4. Squash-merge into `main`; `main` is always deployable.

Task IDs (`T-001`, `US-DOC-01`, `FR-PROC-03`) tie every commit and PR back to the requirements.

## License

To be decided before the first public release. Until then the repository is private and all rights
are reserved.
