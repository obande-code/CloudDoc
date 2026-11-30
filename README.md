# CloudDoc

Cloud-native document management and processing API.

CloudDoc gives a team one authoritative place to store documents, validate them, extract their
metadata, and answer the question *"is this document processed, and did it pass?"* without asking
a person. It is an API-first platform built with Django REST Framework on PostgreSQL, with
asynchronous processing by Celery workers and binaries in S3-compatible object storage.

> **Status: planning complete, implementation not started.** This repository currently contains the
> product requirements, user stories, API specification, architecture and delivery tracker that the
> code will be built against. See the [roadmap](#roadmap).

---

## Table of contents

- [What it does](#what-it-does)
- [Documentation](#documentation)
- [Architecture at a glance](#architecture-at-a-glance)
- [Planned repository layout](#planned-repository-layout)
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
| [Architecture](docs/architecture.md) | Diagrams, data model, flows, security, ADRs, testing strategy |
| [Contributing](CONTRIBUTING.md) | Branching model, commit conventions, review and release process |
| [Task tracker](TASKS.md) | Live delivery plan and status |

## Architecture at a glance

```mermaid
graph LR
    C[API clients] --> LB[Load balancer / TLS]
    LB --> API[Django REST API<br/>stateless × N]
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

## Planned repository layout

```
CloudDoc/
├── docs/                     # requirements, stories, API spec, architecture
├── config/                   # Django project: settings split, urls, celery, asgi/wsgi
├── apps/
│   ├── accounts/             # users, roles, auth endpoints
│   ├── projects/             # projects, membership, permissions
│   ├── documents/            # ingest, storage, download, domain state machine
│   ├── processing/           # celery tasks, extractors, validators
│   └── audit/                # status history, transition events
├── tests/                    # integration, security matrix, parser fixtures
├── docker-compose.yml        # postgres + redis + minio + api + worker
├── Dockerfile                # one image, two commands
├── pyproject.toml            # deps, ruff, mypy, pytest
└── TASKS.md
```

## Roadmap

| Milestone | Scope | State |
|---|---|---|
| **M0 — Foundation** | Repo, conventions, CI, Compose stack, health checks | 🟡 Docs done, code pending |
| **M1 — Identity** | Register, login, refresh/revoke, roles | ⬜ Not started |
| **M2 — Projects** | Projects and membership with isolation tests | ⬜ Not started |
| **M3 — Documents** | Upload, validation, list, download, soft delete | ⬜ Not started |
| **M4 — Processing** | Async extraction, retries, reprocess, full history | ⬜ Not started |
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
