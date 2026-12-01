# CloudDoc — Task Tracker

Single source of truth for delivery status. Update this file in the PR that changes a task's state.

**How to update:** mark the status, add the PR number, and keep the table ordered by ID. Do not
delete completed tasks — the history is part of the record.

**Status legend:** `todo` · `in-progress` · `review` · `blocked` · `done`

**Last updated:** 2026-11-30

> **Stack note (2026-11-30):** implementation moved to FastAPI at the project owner's request, so
> ADR-001 in [`docs/architecture.md`](docs/architecture.md) is superseded. Task text that names
> Django/DRF stays as the original plan of record until the tracker is re-baselined; milestones,
> requirements and acceptance criteria are unchanged.

---

## Summary

| Milestone | Tasks | Done | In progress | Remaining |
|---|:--:|:--:|:--:|:--:|
| M0 — Foundation | 11 | 8 | 1 | 2 |
| M1 — Identity | 7 | 6 | 0 | 1 |
| M2 — Projects | 6 | 0 | 0 | 6 |
| M3 — Documents | 11 | 0 | 0 | 11 |
| M4 — Processing | 12 | 0 | 1 | 11 |
| M5 — Hardening | 7 | 1 | 0 | 6 |
| **Total** | **54** | **15** | **2** | **37** |

---

## M0 — Foundation

Goal: a repository a new contributor can clone, run, and trust.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-001 | Write product requirements document | — | done | — |
| T-002 | Write user stories with acceptance criteria | — | done | — |
| T-003 | Define API capabilities and error registry | — | done | — |
| T-004 | Draw initial architecture (context, components, ER, flows) | — | done | — |
| T-005 | Establish branching and commit conventions | — | done | — |
| T-006 | Create README and task tracker | — | done | — |
| T-007 | Scaffold Django project, settings split, `pyproject.toml` | ADR-008 | todo | — |
| T-008 | Docker Compose: postgres, redis, minio, api, worker | — | done | — |
| T-009 | Add CI: ruff, mypy, pytest, migration check, OpenAPI schema diff | — | in-progress | — |
| T-010 | Health endpoints `/healthz` and `/readyz` with dependency checks | FR-OPS-01 | done | — |
| T-011 | Structured JSON logging + `X-Request-ID` middleware | FR-OPS-02 | todo | — |

**Status note:** T-008 ships PostgreSQL, Redis, S3-compatible object storage (private bucket
bootstrap), the API, a Celery worker and one-shot migrations, with persistent volumes and health
checks. The object store is Silo, a maintained MinIO-compatible fork pinned by release tag, because
MinIO's community images are no longer published. T-009 now runs ruff, pytest and the Alembic drift
check against PostgreSQL; mypy and the OpenAPI diff remain.

**M0 exit criteria:** `docker compose up` serves `/readyz` green; CI runs lint, types and tests on
every PR; a new contributor can go from clone to passing tests using the README alone.

---

## M1 — Identity

Goal: every request is attributable to a user with a role.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-012 | `User` model: email as username, `platform_role`, `is_active` | FR-AUTH-01, FR-AUTH-04 | done | — |
| T-013 | Registration endpoint with password policy | FR-AUTH-01, US-AUTH-01 | done | — |
| T-014 | Login with JWT access/refresh (simplejwt) | FR-AUTH-02 | done | — |
| T-015 | Refresh rotation + blacklist on logout | FR-AUTH-05 | done | — |
| T-016 | `/auth/me` read and update; password change revokes sessions | FR-AUTH-06 | todo | — |
| T-017 | Role permission classes (`admin` vs `member`) | FR-AUTH-04 | done | — |
| T-018 | Login throttling and generic failure responses | NFR security | done | — |

**Status note:** T-014/T-015 ship HS256 access tokens (PyJWT) plus opaque, single-use refresh
tokens with family reuse detection and logout revocation. See `docs/security.md` §5.

**Deferred:** password reset email flow (FR-AUTH-07) until transactional email is chosen.

---

## M2 — Projects

Goal: hard isolation between teams, proven by tests.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-019 | `Project` and `Membership` models with unique constraints | FR-PROJ-01/02 | todo | — |
| T-020 | Project CRUD endpoints, owner set on create | FR-PROJ-01 | todo | — |
| T-021 | Membership add/update/remove with last-owner guard | FR-PROJ-02 | todo | — |
| T-022 | `for_user()` queryset manager and object permissions | FR-PROJ-03 | todo | — |
| T-023 | Project archival with name confirmation | FR-PROJ-05 | todo | — |
| T-024 | Cross-project isolation test matrix (every endpoint × every role) | US-PROJ-03 | todo | — |

**M2 exit criteria:** no endpoint returns another project's data to a non-member; matrix tests
cover viewer/editor/owner/admin against foreign and own resources.

---

## M3 — Documents

Goal: safe ingest, correct storage, permission-checked retrieval.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-025 | `Document` model, storage key scheme, checksum column | FR-DOC-05 | done | — |
| T-026 | Storage adapter (S3-compatible) with streaming upload/download | FR-DOC-07 | done | — |
| T-027 | Multipart upload endpoint with size and MIME allow-list | FR-DOC-01/02/03 | todo | — |
| T-028 | Magic-byte sniffing and `MIME_MISMATCH` / `EMPTY_FILE` codes | FR-VALID-01/02 | todo | — |
| T-029 | SHA-256 computation and optional client checksum verification | FR-DOC-04 | todo | — |
| T-030 | List endpoint: pagination, filters, ordering | FR-DOC-06 | todo | — |
| T-031 | Streaming download with range support and `ETag` | FR-DOC-07 | todo | — |
| T-032 | Soft delete + `410 DOCUMENT_DELETED` semantics | FR-DOC-08 | todo | — |
| T-033 | Checksum dedupe within a project | FR-DOC-09 | todo | — |
| T-034 | `Idempotency-Key` middleware with 24 h response cache | FR-DOC-10 | todo | — |
| T-035 | Orphan cleanup job for storage objects without a row | ADR-003 | done | — |

**Status note (object storage):** documents can bypass the API process entirely. A ticket reserves
the row and returns a presigned `POST` policy pinned to one key, one media type and an exact byte
range; the client uploads straight to the private bucket; confirmation verifies existence, size,
media type and magic bytes, records the SHA-256 and ETag, and moves the document through
`uploaded -> validating -> queued`. Downloads use five-minute presigned GETs. The API authenticates
as a dedicated identity scoped to object read/write/delete in the bucket, upload tickets expire,
rejected objects are deleted, and both a per-project and a per-account storage quota are enforced
when a ticket is issued. A Celery beat schedule
(`clouddoc.purge_expired_uploads`, every 15 minutes by default) deletes objects whose ticket
expired before confirmation and archives their rows, retrying next sweep if storage is down.
Multipart ingest remains available.

---

## M4 — Processing

Goal: work leaves the request path and status becomes trustworthy.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-036 | Status state machine + `IllegalTransition` + guard test | FR-STAT-01/02 | todo | — |
| T-037 | `StatusEvent` append-only table and transition writer | FR-STAT-03 | todo | — |
| T-038 | `/documents/{id}/status` with revision + 5 s cache | FR-STAT-05/06 | todo | — |
| T-039 | `/documents/{id}/history` cursor-paginated | FR-STAT-04 | todo | — |
| T-040 | Celery wiring, queues (`default`, `processing`), time limits | FR-PROC-02/05 | in-progress | — |
| T-041 | `process_document` task skeleton with stale-revision guard | FR-PROC-05 | todo | — |
| T-042 | PDF extractor (title, author, page count) | FR-META-03 | todo | — |
| T-043 | DOCX / XLSX / CSV extractors | FR-META-03 | todo | — |
| T-044 | `DocMetadata` persistence, idempotent per revision | FR-META-01/05 | todo | — |
| T-045 | Retry with exponential backoff and `last_error` capture | FR-PROC-03 | todo | — |
| T-046 | Reprocess and re-extract endpoints | FR-PROC-04, FR-META-05 | todo | — |
| T-047 | Parser golden-file fixtures and timeout/poison tests | ADR-002 | todo | — |

**Status note:** `app/worker.py` provides the Celery app, JSON-only serialization and time limits,
and Compose runs it; document tasks and named queues remain.

**Deferred:** per-project required metadata fields (FR-VALID-03) — schema reserved in
`Project.settings.validation`.

---

## M5 — Hardening

Goal: meet the NFR targets and ship `v0.1.0`.

| ID | Task | Refs | Status | PR |
|---|---|---|---|---|
| T-048 | Prometheus metrics endpoint (queue depth, latency, outcomes) | FR-OPS-03 | todo | — |
| T-049 | OpenAPI schema committed, CI diff check, docs page | API §7 | todo | — |
| T-050 | Load test: read, status poll, 10 MB upload p95 targets | NFR perf | todo | — |
| T-051 | Backup and restore rehearsal for Postgres + object storage | NFR availability | todo | — |
| T-052 | Security review pass: authz matrix, upload surface, secrets | NFR security | done | — |
| T-053 | Deployment runbook and rollback procedure | ADR-008 | todo | — |
| T-054 | Changelog and `v0.1.0` tag | — | todo | — |

---

## Blocked / open questions

| ID | Question | Blocks | Owner |
|---|---|---|---|
| Q-01 | Per-project storage quotas in v0.1? | T-027 policy limits | Product |
| Q-02 | Transactional email provider for password reset | T-012 follow-up | Platform |
| Q-03 | Archived document retention period | T-032 purge job | Compliance |
| Q-04 | Managed Postgres with replica from day one? | T-051 topology | Platform |

---

## Definition of Done (applies to every task)

Acceptance criteria tested · `pytest`/`ruff`/`mypy`/schema check green · docs and this tracker
updated · squash-merged with a Conventional Commit title referencing the task ID · no orphaned TODOs.
