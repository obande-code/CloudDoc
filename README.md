# CloudDoc

Cloud-native document management and processing API.

CloudDoc gives a team one authoritative place to store documents, validate them, extract their
metadata, and answer the question *"is this document processed, and did it pass?"* without asking
a person. It is an API-first platform built with FastAPI on Python 3.11+ and PostgreSQL 16, with
asynchronous processing and S3-compatible object storage planned for the next milestones.

> **Status: PostgreSQL-backed API implemented.** Product requirements, user stories, API
> specification, architecture and delivery tracker are complete, and the FastAPI application
> exposes versioned project and document endpoints with validation, consistent errors and Swagger
> documentation. Persistence runs on PostgreSQL through SQLAlchemy models, repositories and
> Alembic migrations. Celery workers, metadata extraction and object storage are still to come.
> See the [roadmap](#roadmap).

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
│   ├── core/                  # settings, errors, request IDs, pagination, tokens
│   ├── db/                    # declarative base, models, engine and session factory
│   ├── domain/                # document lifecycle state machine
│   ├── repositories/          # SQLAlchemy data access
│   ├── schemas/               # Pydantic request/response models
│   ├── services/              # business rules and validation
│   └── api/v1/                # versioned routers and endpoints
├── migrations/                # Alembic revisions
├── alembic.ini
├── tests/                     # API contract, persistence and authorization tests
├── docs/                      # requirements, stories, API spec, database, architecture
├── pyproject.toml             # dependencies, pytest and ruff config
├── .env.example
└── TASKS.md
```

## Roadmap

| Milestone | Scope | State |
|---|---|---|
| **M0 — Foundation** | Repo, conventions, CI, Compose stack, health checks | 🟡 App scaffold, PostgreSQL and health probes done; Docker/CI pending |
| **M1 — Identity** | Register, login, refresh/revoke, roles | 🟡 Register/login/me implemented; refresh/revoke pending |
| **M2 — Projects** | Projects and membership with isolation tests | 🟡 CRUD, membership, archival persisted in PostgreSQL |
| **M3 — Documents** | Upload, validation, list, download, soft delete | 🟡 PostgreSQL persistence and endpoints done; object storage pending |
| **M4 — Processing** | Async extraction, retries, reprocess, full history | 🟡 Status/history API only; workers pending |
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
