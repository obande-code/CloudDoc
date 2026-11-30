# CloudDoc — Initial Architecture

- **Status:** Proposed (v0.1)
- **Last updated:** 2026-11-30
- **Scope:** Logical, runtime and data architecture for the MVP described in
  [product-requirements.md](./product-requirements.md).

---

## 1. Design principles

1. **API-first.** Every capability is an HTTP resource; there is no hidden UI-only path.
2. **Async by default for heavy work.** Request handlers validate and persist; workers do the
   expensive, failure-prone work.
3. **One source of truth for state.** Document status lives in PostgreSQL and changes only through
   a single domain transition function that also writes the audit event.
4. **Stateless web tier.** Any API process can serve any request; sessions live in the token, files
   live in object storage.
5. **Fail loudly, retry safely.** Every job is idempotent and every retry is bounded.
6. **Boring technology.** PostgreSQL, Redis, S3-compatible storage, Django. No new infrastructure
   unless a requirement demands it.

## 2. Context diagram

```mermaid
graph TB
    subgraph Clients
        A[Ana — API client / SDK]
        B[Web UI — post-MVP]
        C[Operator tooling / curl]
    end

    subgraph CloudDoc["CloudDoc Platform"]
        API[Django REST API<br/>stateless, N replicas]
        W[Celery Workers<br/>processing + extraction]
        BEAT[Celery Beat<br/>scheduled cleanup]
        PG[(PostgreSQL 15<br/>metadata, status, audit)]
        RD[(Redis<br/>broker, cache, rate limits)]
        S3[(S3-compatible object storage<br/>document binaries)]
    end

    L[Load balancer / TLS]
    OBS[Observability<br/>logs · metrics · traces]

    A --> L
    B --> L
    C --> L
    L --> API
    API --> PG
    API --> RD
    API --> S3
    API -- enqueue job --> RD
    RD -- consume job --> W
    W --> PG
    W --> S3
    BEAT --> RD
    API -.-> OBS
    W -.-> OBS

    classDef store fill:#eef2ff,stroke:#4f46e5,color:#1e1b4b
    class PG,RD,S3 store
```

## 3. Container / component view

```mermaid
graph LR
    subgraph API["Django REST API"]
        direction TB
        MW[Middleware<br/>request-id · auth · ratelimit · logging]
        AUTHV[auth app<br/>register · login · tokens]
        PROJV[projects app<br/>CRUD · membership]
        DOCV[documents app<br/>upload · download · list]
        STATV[status app<br/>status · history]
        DOM[Domain layer<br/>DocumentStateMachine · ValidationEngine]
        REPO[Repositories / ORM<br/>select_related · scoped querysets]
        MW --> AUTHV & PROJV & DOCV & STATV
        AUTHV & PROJV & DOCV & STATV --> DOM
        DOM --> REPO
    end

    subgraph Worker["Celery worker"]
        T1[process_document]
        T2[extract_metadata]
        T3[validate_document]
        T4[cleanup_orphans]
        T1 --> T2 --> T3
    end

    REPO --> PG[(PostgreSQL)]
    REPO --> S3[(Object storage)]
    DOCV -- enqueue --> REDIS[(Redis)]
    REDIS -- dequeue --> T1
    T1 --> S3
    T1 --> REPO
```

## 4. Technology stack

| Layer | Choice | Rationale |
|---|---|---|
| Runtime | Python 3.12+ | Matches DRF ecosystem; typed with `mypy` |
| Web framework | Django 5 + Django REST Framework | Serializers, permissions, browsable/OpenAPI schema for free |
| Auth | `djangorestframework-simplejwt` + token blacklist | Stateless access tokens, revocable refresh tokens |
| Database | PostgreSQL 15 | Transactions, JSONB for metadata/validation payloads, row-level locking for checksum dedupe |
| Queue | Celery + Redis broker | Mature retries/backoff/time limits; Redis doubles as cache and rate-limit store |
| Storage | S3-compatible (MinIO locally, S3/Spaces in prod) | Presigned URLs, encryption at rest, streamed reads |
| Schema/doc | `drf-spectacular` | OpenAPI 3.1 generated from code, checked in CI |
| Container | Docker + Docker Compose (dev), any container platform (prod) | Same image for API and worker |
| CI | GitHub Actions | Lint, typecheck, migrations check, tests, schema diff |
| Observability | `structlog` JSON logs, `django-prometheus`, OpenTelemetry traces | Request ID correlation across API and worker |

## 5. Runtime flows

### 5.1 Upload (synchronous path)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API
    participant S as Object storage
    participant P as PostgreSQL
    participant R as Redis (broker)

    C->>A: POST /projects/{id}/documents (multipart)
    A->>A: Authenticate, resolve project role (editor+)
    A->>A: Structural validation: size, MIME allow-list, magic bytes
    alt invalid
        A-->>C: 413 / 415 / 422 with reason code
    else valid
        A->>A: Stream to temp, compute SHA-256
        A->>P: BEGIN — insert document (status=uploaded, checksum)
        A->>S: PUT object documents/{project}/{doc_id}/v1
        A->>P: append event uploaded; UPDATE status=queued
        A->>P: COMMIT
        A->>R: enqueue process_document(doc_id, revision)
        A-->>C: 201 {id, status:"queued", revision:1}
    end
```

The object write and row insert share a transaction boundary in intent: if the object PUT fails the
transaction rolls back and no document exists. An orphan-cleanup job reconciles the rare case where
the process dies between the PUT and the commit.

### 5.2 Processing (asynchronous path)

```mermaid
sequenceDiagram
    autonumber
    participant R as Redis
    participant W as Worker
    participant S as Object storage
    participant P as PostgreSQL

    R->>W: process_document(doc_id, revision)
    W->>P: load document FOR UPDATE, check revision is current
    alt stale revision
        W-->>P: record outcome=stale_revision, no transition
    else current
        W->>P: transition queued → processing
        W->>S: stream object (never fully buffered)
        W->>W: extract metadata (per-format parser, 120 s timeout)
        W->>W: evaluate validation rules
        alt success
            W->>P: save metadata (revision+1), transition → valid|invalid
        else transient error
            W->>P: record attempt, transition stays processing
            W-->>R: retry with backoff (30s, 2m, 8m)
        else exhausted
            W->>P: transition → failed, store last_error
        end
    end
```

### 5.3 Status read

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant Cache as Redis cache
    participant P as PostgreSQL

    C->>A: GET /documents/{id}/status
    A->>A: permission check via project membership
    A->>Cache: get status:{doc_id}
    alt hit
        Cache-->>A: {status, revision, updated_at}
    else miss
        A->>P: SELECT status, revision, updated_at
        A->>Cache: set with 5 s TTL (invalidated on transition)
    end
    A-->>C: 200 {status, revision, updated_at}
```

The 5-second cache exists because polling is the dominant read pattern; invalidation happens in the
same code path that performs a transition, so a cached value can never be *older* than one poll
interval behind reality.

## 6. Data model

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : has
    PROJECT ||--o{ MEMBERSHIP : grants
    USER ||--o{ DOCUMENT : uploads
    PROJECT ||--o{ DOCUMENT : contains
    DOCUMENT ||--|| DOC_METADATA : has
    DOCUMENT ||--o{ STATUS_EVENT : logs
    DOCUMENT ||--o{ VALIDATION_RESULT : produces
    DOCUMENT ||--o{ PROCESSING_JOB : queued_as
    USER ||--o{ IDEMPOTENCY_KEY : scopes
    PROJECT ||--o{ VALIDATION_RULE : defines

    USER {
        uuid id PK
        citext email UK
        text password_hash
        text name
        text platform_role "admin|member"
        timestamptz created_at
        bool is_active
    }
    PROJECT {
        uuid id PK
        text name
        text description
        uuid owner_id FK
        bool is_archived
        jsonb settings
        int revision
        timestamptz created_at
    }
    MEMBERSHIP {
        uuid id PK
        uuid project_id FK
        uuid user_id FK
        text project_role "owner|editor|viewer"
        timestamptz created_at
    }
    DOCUMENT {
        uuid id PK
        uuid project_id FK
        uuid uploaded_by FK
        text filename
        text mime_type
        bigint size_bytes
        text checksum "sha256:..."
        text storage_key
        text status
        int revision
        timestamptz deleted_at
        timestamptz created_at
        timestamptz updated_at
    }
    DOC_METADATA {
        uuid id PK
        uuid document_id FK
        int revision
        jsonb data "page_count, title, author, columns..."
        text extractor_version
        text status "pending|complete|failed"
        timestamptz updated_at
    }
    STATUS_EVENT {
        bigint id PK
        uuid document_id FK
        text from_status
        text to_status
        uuid actor_id FK "nullable = system"
        text reason_code
        int revision
        timestamptz created_at
    }
    VALIDATION_RESULT {
        bigint id PK
        uuid document_id FK
        text rule
        text outcome "pass|fail|error"
        jsonb observed
        text reason_code
        timestamptz created_at
    }
    PROCESSING_JOB {
        uuid id PK
        uuid document_id FK
        int document_revision
        text state "queued|running|done|failed"
        int attempt
        text last_error
        timestamptz created_at
        timestamptz finished_at
    }
    VALIDATION_RULE {
        uuid id PK
        uuid project_id FK
        text field_name
        bool required
        text pattern
    }
    IDEMPOTENCY_KEY {
        text key PK
        uuid user_id FK
        text request_hash
        int response_status
        jsonb response_body
        timestamptz expires_at
    }
```

**Key constraints**

- `DOCUMENT (project_id, checksum) WHERE deleted_at IS NULL` — unique, gives dedupe on re-upload.
- `STATUS_EVENT` is append-only: no `UPDATE`/`DELETE` grants for the application role.
- `MEMBERSHIP (project_id, user_id)` unique.
- Every queryset reachable by a request is filtered by membership; a custom manager
  (`Document.objects.for_user(user)`) makes the unscoped path hard to write by accident.
- Indexes: `DOCUMENT(project_id, created_at DESC)`, `DOCUMENT(status)`,
  `STATUS_EVENT(document_id, id)`, `PROCESSING_JOB(state, created_at)`.

## 7. Domain layer: state machine

```python
# documents/domain/state_machine.py  (illustrative)
ALLOWED: dict[str, set[str]] = {
    "uploaded":   {"validating"},
    "validating": {"invalid", "queued"},
    "queued":     {"processing"},
    "processing": {"valid", "invalid", "failed", "queued"},  # queued = retry
    "failed":     {"queued", "archived"},                     # queued = reprocess
    "invalid":    {"queued", "archived"},                     # queued = reprocess
    "valid":      {"archived"},
    "archived":   set(),
}

def transition(doc, to, *, actor=None, reason="", db_lock=True) -> None:
    """The only way a document's status may change. Writes the audit event in the
    same transaction and bumps revision."""
```

Enforcement: a test asserts that no module outside `documents/domain/` assigns
`document.status = …`. Illegal transitions raise `IllegalTransition`, surfaced as `409
INVALID_STATE`.

## 8. Storage layout

```
s3://clouddoc-prod/
  documents/{project_id}/{document_id}/v1/{safe_filename}
  quarantine/{document_id}/{uuid}          # failed validation before deletion
  exports/{project_id}/{uuid}.zip          # post-MVP audit export
```

- Bucket policy denies public access; the API and worker use IAM-scoped credentials.
- Server-side encryption (SSE-S3/KMS) on by default.
- Lifecycle rule deletes `quarantine/` after 24 h.
- Object keys are never returned to clients as signed URLs in v0.1 (except the stretch presigned
  upload flow), so access always passes through permission checks.

## 9. Security architecture

| Threat | Control |
|---|---|
| Token theft | 15 min access TTL, refresh rotation + blacklist, HTTPS only |
| IDOR / cross-tenant read | Membership-scoped querysets; `404` for non-members; object-level permission on download |
| Malicious uploads | Size cap, MIME allow-list, magic-byte sniffing, quarantine, no execution of content |
| Zip/PDF bombs | Streaming parsers, hard job timeout, memory ceiling per worker |
| Secret leakage | Env/secret manager only; `.env` git-ignored; no secrets in logs or errors |
| Brute force | Per-IP login rate limit, generic `INVALID_CREDENTIALS` |
| Audit tampering | Append-only event table, restricted DB grants |
| Enumeration | Constant-time-ish responses; `404` replaces `403` where membership is unknown |

## 10. Deployment topology

```
                 ┌────────────────┐
   Internet ────►│  TLS terminator │
                 │  / load balancer│
                 └───────┬────────┘
                         │
        ┌────────────────┼───────────────────────────┐
        ▼                ▼                           ▼
 ┌────────────┐   ┌────────────┐            ┌────────────────┐
 │ API x N    │   │ API x N    │   ...      │ Worker x M      │
 │ (stateless)│   │            │            │ Celery queues   │
 └─────┬──────┘   └─────┬──────┘            └────────┬───────┘
       │                │                            │
       └────────┬───────┴────────────┬───────────────┘
                ▼                    ▼               ▼
        ┌──────────────┐    ┌──────────────┐  ┌──────────────┐
        │ PostgreSQL   │    │ Redis        │  │ Object store │
        │ primary +    │    │ broker/cache │  │ versioned    │
        │ replica      │    │ (AOF on)     │  │ bucket       │
        └──────────────┘    └──────────────┘  └──────────────┘
```

- API and worker **share one image**, differ only in the start command.
- Migrations run as a one-shot job *before* new API replicas roll out (never from a web process).
- Separate Celery queues: `default` (status/cleanup) and `processing` (document work) so a poison
  document cannot starve cheap jobs.
- Scaling: API on CPU/latency; workers on queue depth.

## 11. Failure modes

| Failure | Behaviour | Recovery |
|---|---|---|
| Redis down | Uploads return `503`; reads still work; `/readyz` fails | Redis AOF restart; queued uploads retried by clients via idempotency key |
| Worker crash mid-job | Job redelivered after visibility timeout | Idempotent task re-runs safely |
| Storage unavailable | Ingest fails cleanly, no orphan row | Retry; `/readyz` reports `storage` |
| DB failover | Brief `503`s, no writes accepted | Managed PG failover; API retries at the LB |
| Poison document | Bounded retries → `failed` with `last_error` | Owner reprocesses after fix |
| Duplicate job delivery | Stale-revision guard exits early | No state change |
| Clock skew | Timestamps from DB, not app | `timestamptz` everywhere |

## 12. Decisions (ADRs)

**ADR-001 — Django REST Framework over FastAPI.**
DRF gives serializers, permission classes, throttling, and an OpenAPI schema out of the box, and the
Celery/Django ecosystem is mature. FastAPI is faster to type but would require building auth,
throttling and admin tooling. *Trade-off:* higher cold-start and per-request overhead, acceptable at
our NFR targets.

> **Superseded 2026-11-30:** at the project owner's request the API is implemented with FastAPI. The
> rest of this document (async workers, PostgreSQL, object storage, state machine) still applies;
> only the web framework decision changes.

**ADR-002 — Asynchronous Celery workers, not in-request processing.**
Extraction of a 20 MB PDF can take seconds and can fail; blocking a request thread couples API
latency to parser health. *Trade-off:* eventual consistency — clients must poll. Accepted and
documented in the API contract.

**ADR-003 — Object storage for binaries, PostgreSQL for metadata.**
Storing blobs in Postgres complicates backup and bloats the WAL; storing metadata only in S3 makes
filtering impossible. Split accordingly, keyed by `document_id`.

**ADR-004 — Status is a string column with a guarded state machine, not a free-text field.**
A status table would allow arbitrary values; an enum makes migrations painful. A guarded transition
function with a documented allowed-set gives correctness plus cheap migrations.

**ADR-005 — Append-only `STATUS_EVENT` table as the audit trail.**
Requirement FR-STAT-03 (and Priya's audit need) demands history. A separate event table keeps the
`DOCUMENT` row small and makes history cheap to page.

**ADR-006 — Soft delete documents.**
Deletion is a business event with compliance consequences; hard-deleting loses the trail. Binaries
are retained for the retention window, then purged by a scheduled job.

**ADR-007 — Idempotency keys in Postgres, not Redis.**
A replay must survive a Redis restart, and the response body must be attributable to the same
request hash. Rows expire after 24 h via a scheduled cleanup.

**ADR-008 — Single codebase, single image, two roles.**
API and worker share models and domain logic. Splitting into services now would duplicate the domain
layer for no scale benefit at our size.

## 13. Observability

- **Logs:** JSON per line; fields `ts, level, request_id, user_id, project_id, document_id,
  event, duration_ms, status`. Worker logs carry `job_id` and `attempt`.
- **Metrics:** request latency/count by route and status; upload bytes; queue depth; job duration
  histogram; terminal-status counters; retry counter; cache hit ratio.
- **Traces:** OpenTelemetry trace from HTTP request through enqueue to worker completion, linked by
  `request_id` → `job_id`.
- **Alerts:** 5xx rate > 1% (5 min), queue depth > 500 (10 min), failure rate > 5% (15 min),
  `/readyz` failing (1 min).

## 14. Testing strategy

| Level | What | Tooling |
|---|---|---|
| Unit | State machine, validators, parsers, checksum, permission predicates | `pytest` |
| Integration | Endpoints against a real Postgres + MinIO + eager Celery | `pytest-django`, `factory_boy` |
| Async | Job idempotency, retry/backoff, stale revision, timeout | Celery `task_always_eager` + fault injection |
| Contract | OpenAPI schema matches committed snapshot | `drf-spectacular` + schema diff in CI |
| Security | Cross-project access denied on every endpoint (parametrised matrix) | custom `pytest` marks |
| Load | p95 targets for read, status poll, 10 MB upload | `locust` (nightly, not per-PR) |
| Parser fixtures | Golden files per format (PDF, DOCX, XLSX, CSV) | committed fixtures |

## 15. Out of scope for this architecture

Webhooks, OCR/text search, document versioning beyond `v1`, multi-region, per-tenant encryption
keys. Each is additive: a `webhooks` app, an `extraction` service swap, a `document_version` table.

## 16. Open questions

1. Managed PostgreSQL with a read replica from day one, or single instance until M5?
2. Do we need per-project storage quotas (affects `PROJECT.settings` and ingest checks)?
3. Should extraction run in a separate worker pool with stricter memory limits, or one pool with a
   per-task memory cap?
