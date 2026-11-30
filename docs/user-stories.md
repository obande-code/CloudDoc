# CloudDoc — User Stories

Stories are grouped by epic, reference the functional requirements in
[`product-requirements.md`](./product-requirements.md), and are written in the
"As a … I want … so that …" form with testable acceptance criteria.

**Estimation:** points on a Fibonacci scale (1, 2, 3, 5, 8, 13). Anything at 13 must be split
before it enters a sprint.

---

## Epic index

| Epic | ID prefix | Requirement group | Points |
|---|---|---|---|
| Identity & Access | `US-AUTH` | FR-AUTH | 21 |
| Projects & Membership | `US-PROJ` | FR-PROJ | 16 |
| Document Ingest | `US-DOC` | FR-DOC | 34 |
| Validation | `US-VALID` | FR-VALID | 11 |
| Metadata Extraction | `US-META` | FR-META | 13 |
| Processing Pipeline | `US-PROC` | FR-PROC | 21 |
| Status & Audit Trail | `US-STAT` | FR-STAT | 16 |
| Operations | `US-OPS` | FR-OPS | 8 |

---

## Epic: Identity & Access

### US-AUTH-01 — Register an account (3 pts)
**As** a new user **I want** to register with my email and password **so that** I have an
identity on the platform.

- Given a valid, unused email and a password of at least 12 characters, when I POST to
  `/api/v1/auth/register`, then I receive `201` with my user ID and email, and no token.
- Given an email already in use, then I receive `409` with code `EMAIL_TAKEN`.
- Given a password under the minimum length, then I receive `400` with code
  `PASSWORD_TOO_WEAK` and a field-level error.
- Passwords are never returned in any response, and are stored hashed.

**Refs:** FR-AUTH-01

### US-AUTH-02 — Log in and receive tokens (3 pts)
**As** a registered user **I want** to exchange credentials for tokens **so that** I can call
the API.

- Valid credentials return `200` with `access` (15 min TTL) and `refresh` (7 day TTL).
- Invalid credentials return `401` with code `INVALID_CREDENTIALS`, identical for unknown
  email and wrong password (no account enumeration).
- Repeated failed logins from one IP are rate limited and return `429`.

**Refs:** FR-AUTH-02, FR-AUTH-03

### US-AUTH-03 — Refresh and revoke sessions (3 pts)
**As** a user **I want** to refresh or end my session **so that** I stay logged in securely and
can cut off a lost device.

- POSTing a valid refresh token returns a new access token and rotates the refresh token.
- A refresh token already rotated cannot be reused (`401`, code `TOKEN_REVOKED`).
- Logging out blacklists the presented refresh token; the next refresh attempt returns `401`.
- Access tokens remain valid until expiry — the API must not depend on immediate access-token
  revocation, and sensitive operations re-check the user record.

**Refs:** FR-AUTH-05

### US-AUTH-04 — Role-aware permissions (5 pts)
**As** a platform operator **I want** two distinct roles **so that** platform-wide powers are
not handed to ordinary members.

- `admin` can list all projects and all users, and reprocess any document.
- `member` can only act within projects they belong to.
- A `member` calling an admin-only endpoint receives `403` with code `FORBIDDEN_ROLE`, never
  `404`.
- Authorization is enforced server-side; client-provided role headers are ignored.

**Refs:** FR-AUTH-04, FR-PROJ-03

### US-AUTH-05 — Manage own profile (3 pts)
**As** a user **I want** to update my name and password **so that** my account stays current
and safe.

- PATCH on my profile updates allowed fields only (name); email changes require
  re-verification and are out of scope for v0.1.
- Changing my password requires the current password and revokes all existing refresh tokens.
- After a password change, old refresh tokens fail with `401`.

**Refs:** FR-AUTH-06

### US-AUTH-06 — Reset a forgotten password (4 pts)
**As** a user who forgot my password **I want** a reset flow **so that** I can regain access.

- Requesting a reset always returns `202` regardless of whether the email exists.
- The emailed link contains a single-use, time-limited (1 h) token.
- Consuming the token sets a new password and revokes all refresh tokens.

**Refs:** FR-AUTH-07 · *Deferred to post-MVP if email delivery is not yet wired.*

---

## Epic: Projects & Membership

### US-PROJ-01 — Create a project (2 pts)
**As** an Ana-style integrator **I want** to create a project **so that** related documents are
grouped.

- POST `/api/v1/projects` with a name returns `201` and the project with me as `owner`.
- An empty or whitespace-only name returns `400` code `NAME_REQUIRED`.
- A duplicate name within my own projects returns `409` code `DUPLICATE_PROJECT`.

**Refs:** FR-PROJ-01, FR-PROJ-04

### US-PROJ-02 — Invite and remove members (5 pts)
**As** a project owner **I want** to add colleagues and assign their project role **so that** the
right people can work on the documents.

- Owner adds a member by email with role `editor` or `viewer`; response is `201`.
- Adding an email with no account returns `422` code `USER_NOT_FOUND` (no silent invites in v0.1).
- Adding an existing member updates nothing and returns `409` code `ALREADY_MEMBER`.
- Removing a member is immediate; their next request to that project returns `403`.
- The last owner cannot be removed or demoted (`409` code `LAST_OWNER`).

**Refs:** FR-PROJ-02

### US-PROJ-03 — Isolation between projects (3 pts)
**As** Ravi **I want** to be sure I only ever see my projects **so that** data stays compartmentalised.

- Listing projects returns only memberships; admins get all.
- Requesting another user's project by ID returns `404` (existence is not confirmed).
- A viewer in project A cannot read a document in project B even with the correct document ID.

**Refs:** FR-PROJ-03

### US-PROJ-04 — Archive a project (3 pts)
**As** an owner **I want** to archive a finished project **so that** it stops accepting uploads
without losing history.

- POST `/projects/{id}/archive` requires `{"confirm": "<project name>"}`; a mismatch returns `400`.
- Archived projects reject new uploads with `409` code `PROJECT_ARCHIVED`.
- Documents become `archived` and remain downloadable by owners for the retention period.

**Refs:** FR-PROJ-05

---

## Epic: Document Ingest

### US-DOC-01 — Upload a document (5 pts)
**As** an editor **I want** to upload a file to a project **so that** CloudDoc can store and
process it.

- Multipart POST `/api/v1/projects/{id}/documents` with a file returns `201` with the document
  resource: `id`, `filename`, `mime_type`, `size_bytes`, `checksum`, `status`, `created_at`.
- The response arrives before processing completes; `status` is `uploaded` or `queued`.
- The document is immediately downloadable by anyone with project read access.
- Missing file part returns `400` code `FILE_REQUIRED`.

**Refs:** FR-DOC-01, FR-DOC-05

### US-DOC-02 — Reject unsupported or oversized files (3 pts)
**As** Sam the operator **I want** bad uploads refused at the edge **so that** storage and workers
are not wasted.

- An unsupported MIME type returns `415` code `UNSUPPORTED_MEDIA_TYPE` listing the allowed types.
- A file over 25 MB returns `413` code `FILE_TOO_LARGE`.
- A file whose bytes contradict its declared type (e.g. `.pdf` that is not a PDF) returns `422`
  code `MIME_MISMATCH`.
- Rejections create no document record and store no bytes.

**Refs:** FR-DOC-02, FR-DOC-03, FR-VALID-01

### US-DOC-03 — Verify integrity via checksum (2 pts)
**As** Ana the integrator **I want** checksum verification **so that** a truncated upload fails
loudly instead of becoming a corrupt document.

- Supplying `X-Content-SHA256` matching the received bytes returns `201` and stores the checksum.
- A mismatch returns `422` code `CHECKSUM_MISMATCH` and deletes the stored object.
- Omitting the header is allowed; the server still computes and stores the checksum.

**Refs:** FR-DOC-04

### US-DOC-04 — List and filter documents (3 pts)
**As** Ravi **I want** to list a project's documents with filters **so that** I can find what needs
attention.

- GET `/api/v1/projects/{id}/documents` returns a paginated envelope with `next`/`previous`.
- Filters: `status`, `mime_type`, `created_after`, `created_before`, `q` (filename substring).
- Ordering: `-created_at` by default; `size_bytes`, `filename` supported.
- Soft-deleted documents never appear.
- An invalid filter value returns `400` with code `INVALID_FILTER` naming the parameter.

**Refs:** FR-DOC-06

### US-DOC-05 — Download a document (3 pts)
**As** a project member **I want** to stream the original file **so that** I can open it locally.

- GET `/api/v1/documents/{id}/content` streams the bytes with the original `Content-Type`,
  correct `Content-Length`, and a `Content-Disposition` filename.
- Checksum in the response matches the stored checksum.
- A user without project access receives `404`.
- A soft-deleted document returns `410` code `DOCUMENT_DELETED`.

**Refs:** FR-DOC-07, FR-DOC-08

### US-DOC-06 — Soft-delete a document (2 pts)
**As** an editor **I want** to delete a document **so that** it leaves the working set while the
audit trail survives.

- DELETE returns `204`; subsequent GETs return `410`, listings omit it.
- A deletion event is appended to the audit trail with my user ID.
- Only owners and admins may delete; editors receive `403`.

**Refs:** FR-DOC-08, FR-STAT-03

### US-DOC-07 — Avoid duplicate ingestion (5 pts)
**As** Ana **I want** repeat uploads to be safe **so that** a retried HTTP request does not create
two documents.

- Sending the same `Idempotency-Key` within 24 h returns the original status and body, with header
  `Idempotent-Replay: true`.
- Uploading identical bytes (same checksum) to the same project returns the existing document with
  `200` instead of `201`.
- Concurrent requests with the same key: exactly one document is created; the other waits or
  replays.

**Refs:** FR-DOC-09, FR-DOC-10

### US-DOC-08 — Presigned upload for large files (8 pts)
**As** Ana **I want** to upload directly to object storage **so that** large files don't traverse
the API.

- POST `/api/v1/projects/{id}/documents/upload-url` returns a presigned PUT URL, required
  headers, an object key, and an expiry of 15 minutes.
- The client then calls `/documents/{id}/complete` with the checksum; only then is the document
  enqueued.
- An expired URL returns `403` from storage; the completion call for a missing object returns
  `422` code `OBJECT_MISSING`.
- The object is never publicly readable.

**Refs:** FR-DOC-01 · *Post-MVP stretch; keep design compatible.*

---

## Epic: Validation

### US-VALID-01 — Surface structural validation results (3 pts)
**As** Ravi **I want** to see exactly why a file was rejected **so that** I can tell the sender
what to fix.

- Each rejected upload returns `code`, `message`, and `field` (when applicable).
- Reason codes are a closed, documented set: `FILE_TOO_LARGE`, `UNSUPPORTED_MEDIA_TYPE`,
  `MIME_MISMATCH`, `EMPTY_FILE`, `CHECKSUM_MISMATCH`.
- Codes are stable strings, safe for client branching; messages are human-readable and may change.

**Refs:** FR-VALID-01, FR-VALID-02

### US-VALID-02 — Required metadata per project (5 pts)
**As** an owner **I want** to require certain metadata fields **so that** documents can't be
accepted half-described.

- Owners configure required fields on the project (`validation.required_fields`).
- A document missing a required field ends in `invalid` with code `MISSING_REQUIRED_FIELD` and the
  field name.
- Changing the rule set triggers re-validation of existing documents on next processing; it does
  not retroactively flip statuses in bulk.
- Validation results are retrievable at `/documents/{id}/validation`.

**Refs:** FR-VALID-03, FR-VALID-04

### US-VALID-03 — Persist validation history (3 pts)
**As** Priya the auditor **I want** a record of every validation attempt **so that** I can show
what was checked and when.

- Each attempt stores rule, outcome, observed value, and timestamp.
- Re-running validation appends rather than overwrites.
- History is read-only through the API.

**Refs:** FR-VALID-04, FR-STAT-03

---

## Epic: Metadata Extraction

### US-META-01 — Get baseline metadata (3 pts)
**As** Ana **I want** filename, type, size, checksum and page count without downloading **so that**
I can index documents in my own system.

- GET `/api/v1/documents/{id}` includes the metadata block once extraction completes.
- Before completion, `metadata.status` is `pending` and the document's own fields are still present.
- `page_count` is `null` for formats that don't have pages, never `0` or an error.

**Refs:** FR-META-01, FR-META-02

### US-META-02 — Format-specific extraction (5 pts)
**As** Ravi **I want** document properties pulled from the file **so that** I don't retype them.

- PDF: title, author, page count. DOCX: title, author. CSV/XLSX: column headers, row count.
- Unreadable/corrupt files leave extraction `failed` without failing the document download.
- Values are stored as JSON with a documented schema per format.

**Refs:** FR-META-03

### US-META-03 — Re-run extraction (3 pts)
**As** Sam **I want** to re-extract metadata **so that** I can recover from a bad parser release.

- POST `/documents/{id}/extract` on an owner-permitted document enqueues extraction.
- Running it twice yields the same metadata record, updated in place, with `revision` incremented.
- The document status goes through the legal transitions only; a `valid` document returns to
  `processing` and back.

**Refs:** FR-META-05, FR-PROC-05

### US-META-04 — Extraction is non-blocking (2 pts)
**As** Ana **I want** uploads to return immediately **so that** my client isn't held hostage by a
slow parser.

- Upload p95 stays under 2 s for a 10 MB file regardless of extraction duration.
- With workers stopped, uploads still succeed and documents stay `queued`.

**Refs:** FR-META-04, FR-PROC-02

---

## Epic: Processing Pipeline

### US-PROC-01 — Asynchronous processing (5 pts)
**As** Sam **I want** processing off the request path **so that** API latency is independent of
document complexity.

- Upload enqueues exactly one job, keyed by document ID + revision.
- The job payload contains no file bytes, only the document ID and revision.
- Killing the worker mid-job returns the job to the queue after the visibility timeout.

**Refs:** FR-PROC-01, FR-PROC-02, FR-PROC-06

### US-PROC-02 — Retries with backoff (5 pts)
**As** Sam **I want** transient failures retried **so that** a flaky dependency doesn't lose
documents.

- Retries use exponential backoff (e.g. 30 s, 2 min, 8 min) up to `MAX_RETRIES` (default 3).
- After the final failure the document moves to `failed` with `last_error` recorded.
- Every attempt appears in the audit trail with attempt number.

**Refs:** FR-PROC-03, FR-STAT-03

### US-PROC-03 — Reprocess a failed document (3 pts)
**As** Ravi **I want** to retry a failed document **so that** I don't have to re-upload it.

- POST `/documents/{id}/reprocess` returns `202` and sets status to `queued`.
- Only `failed` (and `invalid`, by owners) documents can be reprocessed; others return `409`
  code `INVALID_STATE`.
- The trigger and actor are recorded in the audit trail.

**Refs:** FR-PROC-04

### US-PROC-04 — Idempotent processing (5 pts)
**As** Sam **I want** duplicate jobs to be harmless **so that** a redelivered message doesn't
double-process.

- Running the same job twice leaves exactly one metadata record and one terminal transition per
  attempt window.
- A job for a stale revision exits early with a `stale_revision` outcome recorded, changing nothing.

**Refs:** FR-PROC-05

### US-PROC-05 — Per-job timeout and poison handling (3 pts)
**As** Sam **I want** pathological files to fail fast **so that** one document can't stall a worker.

- Each job has a hard timeout (default 120 s); exceeding it counts as a failed attempt.
- A job that exceeds the retry budget is not retried again until manually reprocessed.
- Worker memory must not grow with file size (streaming parsers only).

**Refs:** FR-PROC-03, FR-PROC-05

---

## Epic: Status & Audit Trail

### US-STAT-01 — Read current status cheaply (2 pts)
**As** Ana **I want** a tiny status endpoint **so that** polling is cheap for both of us.

- GET `/api/v1/documents/{id}/status` returns `{"status", "revision", "updated_at"}` only.
- Response has no joins to metadata or binary access; p95 < 100 ms.
- `revision` increases monotonically per document and never resets.

**Refs:** FR-STAT-04, FR-STAT-05, FR-STAT-06

### US-STAT-02 — Enforce legal transitions (5 pts)
**As** Ravi **I want** statuses to be trustworthy **so that** "valid" always means valid.

- Transitions are defined in one table and enforced in the domain layer.
- An illegal transition raises a domain error, is logged, and returns `409` code
  `INVALID_STATE` if surfaced to a client.
- No view or serializer writes `status` directly; a test fails the build if any module outside the
  domain sets it.

**Refs:** FR-STAT-01, FR-STAT-02

### US-STAT-03 — Full transition history (3 pts)
**As** Priya **I want** the complete lifecycle **so that** I can audit any document.

- GET `/documents/{id}/history` returns ordered events: `from`, `to`, `actor`, `reason`,
  `created_at`, `revision`.
- Events are append-only; there is no update or delete endpoint.
- History survives document deletion (soft) and project archival.

**Refs:** FR-STAT-03, FR-STAT-04

### US-STAT-04 — Detect stale status (2 pts)
**As** Ana **I want** a revision number **so that** out-of-order responses don't confuse my client.

- A status read includes `revision`; clients can ignore responses with a lower revision than they
  have already seen.
- Revisions increase on every transition, including reprocess resets.

**Refs:** FR-STAT-06

---

## Epic: Operations

### US-OPS-01 — Health and readiness (2 pts)
**As** Sam **I want** probes **so that** the platform and orchestrator know when a pod is usable.

- `/healthz` returns `200` when the process is alive, without touching dependencies.
- `/readyz` returns `200` only when database, broker and storage are reachable; otherwise `503`
  with a per-dependency breakdown.

**Refs:** FR-OPS-01

### US-OPS-02 — Traceable logs and errors (3 pts)
**As** Sam **I want** one request ID threaded through logs and errors **so that** I can trace a
single failing upload end to end.

- Every response carries `X-Request-ID`; a supplied value is honoured, otherwise generated.
- Log lines are JSON with `request_id`, `user_id`, `project_id`, `document_id`, `status`, `duration_ms`.
- Error responses include `request_id` so a user can quote it in a support ticket.

**Refs:** FR-OPS-02

### US-OPS-03 — Queue and failure metrics (3 pts)
**As** Sam **I want** queue depth and failure rate exposed **so that** I can alert on them.

- `/metrics` (Prometheus format) exposes queue depth, job duration histogram, retry count, and
  document terminal-status counters.
- Metrics endpoint is not publicly reachable (network-restricted or token-protected).

**Refs:** FR-OPS-03

---

## Dependency ordering

```
US-AUTH-*  ──►  US-PROJ-*  ──►  US-DOC-01/02/03  ──►  US-VALID-01  ──►  US-PROC-01
                                      │                                    │
                                      ├──► US-DOC-04/05/06                 ├──► US-META-01/02
                                      └──► US-STAT-01/02/03  ◄─────────────┘
                                                                           └──► US-PROC-02/03/04/05
US-OPS-01/02 run in parallel from M0.  US-DOC-07 (idempotency) after US-DOC-01 stabilises.
```

## Definition of Done

A story is done when: acceptance criteria are covered by automated tests, the endpoint appears in
the OpenAPI schema, the README/API docs are updated, the audit trail requirements hold, CI is green,
and the PR is reviewed and merged following [`CONTRIBUTING.md`](../CONTRIBUTING.md).
