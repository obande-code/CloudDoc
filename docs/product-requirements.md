# CloudDoc — Product Requirements Document

- **Document owner:** Product
- **Status:** Draft v1.0
- **Last updated:** 2026-11-30
- **Target release:** v0.1.0 (MVP)

---

## 1. Purpose

This document defines what CloudDoc must do in its first release and what is deliberately
deferred. It is the source of truth for scope; anything not listed under "In scope" is not
built without an amendment here.

## 2. Problem statement

Teams accumulate documents — contracts, invoices, compliance certificates, onboarding
papers — across email threads, shared drives and personal machines. As a result:

- There is no single authoritative store, so nobody knows which copy is current.
- Files arrive in whatever format the sender had, and validity (required fields, expiry,
  signatures) is checked by hand, if at all.
- Nobody can answer "is this document processed, and did it pass?" without asking a person.
- Access is uncontrolled; anyone with a link can read anything.

CloudDoc solves this with a single API-first platform that stores documents, validates them
against rules, processes them asynchronously, and exposes an auditable status for every
document at every stage.

## 3. Goals and non-goals

### Goals (v0.1)

1. A user can upload a document and receive a durable, uniquely identified reference to it.
2. Every document belongs to exactly one project, and access is scoped to project membership.
3. Uploads are validated (type, size, integrity) before being accepted for processing.
4. Processing is asynchronous and retryable; clients never block on it.
5. Every document exposes a machine-readable status with a complete history of transitions.
6. Metadata (filename, MIME type, size, checksum, page count, basic extracted fields) is
   available through the API without downloading the file.

### Non-goals (v0.1)

- Document editing, collaborative authoring, or version diffing of content.
- OCR of scanned images and full text search. Metadata extraction only.
- Workflow / approval routing between people.
- A web UI. v0.1 is API-only; a client application consumes the API.
- eSignature provider integration (see roadmap).
- Multi-region deployment, tenant-level data residency.

## 4. Personas

| Persona | Role | Primary need |
|---|---|---|
| **Ana — Integrator** | Backend engineer at a customer | Stable, documented API with predictable errors and idempotent uploads |
| **Ravi — Records owner** | Operations lead owning a project | Know which documents are valid, which failed, and why |
| **Priya — Compliance reviewer** | Auditor | Prove who uploaded or changed what, and when |
| **Sam — Platform operator** | CloudDoc SRE | See queue depth, failure rates, and reprocess failed documents |

## 5. Functional requirements

Requirement IDs are stable and referenced by the user stories, API specification and task
tracker. Priority uses MoSCoW.

### AUTH — Identity and access

| ID | Requirement | Priority |
|---|---|---|
| FR-AUTH-01 | A user registers with email and password; email must be unique across the platform. | Must |
| FR-AUTH-02 | A user authenticates with email/password and receives a short-lived access token and a rotating refresh token. | Must |
| FR-AUTH-03 | Tokens are presented as `Authorization: Bearer <token>`; expired or malformed tokens return `401`. | Must |
| FR-AUTH-04 | Two roles exist: `admin` (platform-wide management) and `member` (project-scoped work). | Must |
| FR-AUTH-05 | Refresh tokens can be revoked on logout; revocation takes effect immediately on refresh attempts. | Must |
| FR-AUTH-06 | A user may update their own profile and password; changing the password revokes existing refresh tokens. | Should |
| FR-AUTH-07 | Password reset by email. | Could |

### PROJ — Projects

| ID | Requirement | Priority |
|---|---|---|
| FR-PROJ-01 | A user can create a project with a name and optional description; the creator becomes its owner. | Must |
| FR-PROJ-02 | A project owner can add or remove members by email, and assign each member a project role (`owner`, `editor`, `viewer`). | Must |
| FR-PROJ-03 | Users only see projects they are a member of; admins see all. | Must |
| FR-PROJ-04 | Project names are unique per owner to avoid accidental duplicates. | Should |
| FR-PROJ-05 | Deleting a project requires explicit confirmation and archives its documents rather than destroying them. | Could |

### DOC — Documents

| ID | Requirement | Priority |
|---|---|---|
| FR-DOC-01 | A project `editor` or `owner` can upload a document to a project (multipart or pre-signed URL flow). | Must |
| FR-DOC-02 | Accepted MIME types in v0.1: PDF, PNG, JPEG, DOCX, XLSX, CSV, TXT. Others are rejected with `415`. | Must |
| FR-DOC-03 | Maximum file size is 25 MB per document; larger uploads are rejected with `413`. | Must |
| FR-DOC-04 | The server computes a SHA-256 checksum on ingest; clients may supply one and it is verified (`422` on mismatch). | Must |
| FR-DOC-05 | Every document has a stable UUID, an owning project, an uploader, a size, a MIME type, a checksum, and timestamps. | Must |
| FR-DOC-06 | Documents can be listed per project with pagination, filtering (status, MIME type, upload date range) and ordering. | Must |
| FR-DOC-07 | Document binary content is streamed from the API with correct `Content-Type` and `Content-Length`; access is permission-checked on every request. | Must |
| FR-DOC-08 | A document can be soft-deleted; soft-deleted documents are excluded from listing and download and return `404`. | Must |
| FR-DOC-09 | Re-uploading an identical checksum to the same project returns the existing document rather than creating a duplicate. | Should |
| FR-DOC-10 | Uploads accept an `Idempotency-Key` header; replaying the same key within 24 hours returns the original response. | Should |

### VALID — Validation

| ID | Requirement | Priority |
|---|---|---|
| FR-VALID-01 | On ingest, a document runs through synchronous structural validation: size, MIME type, magic-byte sniffing, and non-zero length. | Must |
| FR-VALID-02 | A failed structural validation rejects the upload with a machine-readable reason code and a human-readable message. | Must |
| FR-VALID-03 | Each project can define required metadata fields (e.g. `invoice_number`, `issue_date`) that a document must satisfy to reach `valid`. | Should |
| FR-VALID-04 | Validation results are persisted per document with the rule that failed and the observed value. | Must |

### META — Metadata extraction

| ID | Requirement | Priority |
|---|---|---|
| FR-META-01 | Extraction runs asynchronously after a successful upload and produces a metadata record per document. | Must |
| FR-META-02 | Extracted metadata always includes: filename, MIME type, byte size, checksum, and page count where the format supports it. | Must |
| FR-META-03 | Format-specific extraction: PDF title/author/page count; DOCX title/author; CSV/XLSX column headers and row count. | Should |
| FR-META-04 | Extraction never blocks the upload response; the document is usable (downloadable) before extraction finishes. | Must |
| FR-META-05 | Extraction must be re-runnable on demand without duplicating the metadata record (idempotent per document revision). | Must |

### PROC — Processing pipeline

| ID | Requirement | Priority |
|---|---|---|
| FR-PROC-01 | A successful upload enqueues a processing job and returns `202`-style acceptance semantics with the document in `queued`. | Must |
| FR-PROC-02 | Jobs are executed by asynchronous workers, independently of web processes. | Must |
| FR-PROC-03 | Failed jobs retry with exponential backoff up to a configurable maximum, then move the document to `failed`. | Must |
| FR-PROC-04 | An `owner` can trigger reprocessing of a `failed` document; reprocessing resets status to `queued` and records the trigger. | Must |
| FR-PROC-05 | Processing is idempotent: a duplicate job for the same document revision must not corrupt metadata or status. | Must |
| FR-PROC-06 | Job payloads carry the document ID and revision, never the file body. | Must |

### STATUS — Status tracking and audit

| ID | Requirement | Priority |
|---|---|---|
| FR-STAT-01 | Document lifecycle states are fixed and exhaustive: `uploaded`, `validating`, `queued`, `processing`, `valid`, `invalid`, `failed`, `archived`. | Must |
| FR-STAT-02 | Only defined transitions are permitted; an illegal transition is a bug and must be rejected by the domain layer, not silently applied. | Must |
| FR-STAT-03 | Every transition appends an immutable event (from-state, to-state, actor, reason code, timestamp). | Must |
| FR-STAT-04 | The API exposes the current status plus the ordered transition history for a document. | Must |
| FR-STAT-05 | Clients can poll a lightweight status endpoint that returns status and version only, so polling is cheap. | Must |
| FR-STAT-06 | Status responses include a monotonically increasing revision number so clients can detect staleness. | Should |

### OPS — Operations

| ID | Requirement | Priority |
|---|---|---|
| FR-OPS-01 | Health endpoints report liveness and readiness (database, queue broker, storage reachable). | Must |
| FR-OPS-02 | Structured JSON logs include request ID, user ID, project ID and document ID where applicable. | Must |
| FR-OPS-03 | Queue depth and processing failure rate are exposed as metrics. | Should |

## 6. Non-functional requirements

| Area | Requirement |
|---|---|
| **Performance** | p95 < 300 ms for reads and status polling; p95 < 2 s to accept a 10 MB upload on a warm path. Extraction throughput ≥ 20 documents/min per worker. |
| **Scalability** | Stateless API processes behind a load balancer; workers scale horizontally; target 1 M documents and 50 concurrent API users in v0.1. |
| **Availability** | 99.5% monthly for the API. Processing is eventually consistent; a worker outage delays but never loses work. |
| **Security** | TLS only in transit; storage encrypted at rest; no public object URLs, all access mediated and permission-checked by the API; secrets from environment/secret store only. |
| **Privacy** | Document bodies never enter logs or job payloads. Deletion is auditable and removes binary content. |
| **Compatibility** | API is versioned under `/api/v1/`; additive changes only within a major version. |
| **Data integrity** | Checksums verified on ingest; soft deletes preserve audit trail; migrations reviewed and reversible where feasible. |
| **Observability** | Every request carries an `X-Request-ID` (generated if absent) and it appears in logs and error responses. |

## 7. Success metrics

| Metric | Target at 30 days post-MVP |
|---|---|
| Upload success rate (accepted / attempted, excluding rejected validation) | ≥ 98% |
| Documents reaching a terminal status | ≥ 99% |
| Median time from upload to terminal status | < 60 s for files under 10 MB |
| Processing failure rate | < 2% |
| API 5xx rate | < 0.1% |
| Time for a new integrator to upload and poll a document from docs alone | < 30 min |

## 8. Dependencies and assumptions

- Object storage is S3-compatible and reachable from both API and worker processes.
- A Redis instance is available as the Celery broker and result backend.
- PostgreSQL 15+ is the only relational store; no second database is introduced in v0.1.
- Clients tolerate asynchronous processing and are expected to poll or use webhooks (webhooks are post-MVP).

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Unbounded upload sizes exhaust disk or worker memory | Outage | Hard 25 MB cap at the edge and in the serializer; stream to storage, never buffer whole files |
| Poison documents crash the worker repeatedly | Stalled queue | Bounded retries with backoff, dead-letter status `failed`, per-job timeout |
| Illegal status transitions corrupt the audit trail | Loss of trust | Transition table enforced in the domain layer; no direct status writes from views |
| Authorization applied inconsistently across endpoints | Data leak | Central permission classes + object-level checks; endpoint authorization matrix in the API doc |
| Metadata extraction drift between formats | Wrong data downstream | Golden-file tests per supported format in CI |

## 10. Milestones

| Milestone | Contents | Exit criteria |
|---|---|---|
| **M0 — Foundation** | Repo, CI, settings split, Docker Compose, health checks | `docker compose up` serves `/healthz`; CI green |
| **M1 — Identity** | AUTH requirements | Register, login, refresh, revoke with tests |
| **M2 — Projects** | PROJ requirements | Membership-scoped access proven by tests |
| **M3 — Documents** | DOC + VALID requirements | Upload, list, download, delete, validation codes |
| **M4 — Processing** | META + PROC + STATUS requirements | Async extraction, retries, full transition history |
| **M5 — Hardening** | OPS, metrics, load test, docs | NFR targets met; docs complete |

## 11. Open questions

1. Are per-project storage quotas needed in v0.1, or is per-user rate limiting sufficient?
2. Should validation rules be configurable per project at launch, or hard-coded for the first
   three document types?
3. Retention: how long must archived document binaries be kept? Needs a compliance answer.
